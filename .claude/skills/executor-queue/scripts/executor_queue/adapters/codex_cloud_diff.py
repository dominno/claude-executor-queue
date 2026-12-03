"""Codex Cloud deliveries (ADAPTERS): collect the untrusted diff of a ready task (codex cloud diff), inspect it, and
apply it for the lead with git apply -3 in a worktree at the recorded base, never automatically."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shlex

from ..core import paths
from ..core.config import config
from ..core.ledger import append, append_checked, snapshot
from ..core.repo import task_brief
from ..core.review import print_sensitive, sensitive_path, sensitive_warning
from ..core.state import refuse_imported, require_task, unknown_task
from ..core.util import display_name, fail, listed_paths, short, short_reason
from ..core.worktree import task_worktree_target
from ..port import runner
from ..port.runner import worktree_env, worktree_git, WORKTREE_GIT_CONFIG
from .codex_cloud import CODEX_CLOUD, write_cloud_file
from .codex_worktree import same_repository


CODEX_CLOUD_MAX_FILE_BYTES = 1 << 20  # per changed file; config codex_cloud.max_file_bytes overrides it
CODEX_CLOUD_DIFF_TIMEOUT = 120
HUNK_RE = re.compile(r'^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@')
MODE_RE = re.compile(r'^(?:new file mode|deleted file mode|old mode|new mode) ([0-7]{6})$|^index \S+ ([0-7]{6})$')
BINARY_SIZE_RE = re.compile(r'^(?:literal|delta) (\d+)$')
PATH_LINE_RE = re.compile(r'^(?:--- |\+\+\+ |rename from |rename to |copy from |copy to )(.*)$')
SPECIAL_MODES = {'120000': 'symlink', '160000': 'submodule pointer'}


def diff_path(value):
    """A repo-relative path from a diff header (C-quoted, a/ or b/ prefixed, tab-suffixed); None for /dev/null."""
    value = value.split('\t', 1)[0]
    if value.startswith('"') and value.endswith('"') and len(value) > 1:
        value = value[1:-1].encode('latin-1', 'backslashreplace').decode('unicode_escape').encode(
            'latin-1', 'replace').decode('utf-8', 'replace')
    if value == '/dev/null':
        return None
    return value[2:] if value[:2] in ('a/', 'b/') else value


def unsafe_diff_path(path):
    parts = PurePosixPath(path).parts
    return (not path or path.startswith('/') or '\\' in path or '..' in parts or
            any(part.casefold() == '.git' for part in parts) or any(not ch.isprintable() for ch in path))


def same_path_header(line):
    """The path of `diff --git a/P b/P` when both halves are equal (the header alone names a mode-only change)."""
    rest = line[len('diff --git '):]
    half = (len(rest) - 1) // 2
    if rest[:2] == 'a/' and rest[half:half + 3] == ' b/' and rest[2:half] == rest[half + 3:]:
        return rest[2:half]
    return None


def skip_hunk(lines, start, entry):
    """Index of the last line of the hunk opened at lines[start]; '+' lines add to entry['added']."""
    match = HUNK_RE.match(lines[start])
    if not match:
        entry['problems'].append('malformed hunk header')
        return start
    old, new = (int(group) if group is not None else 1 for group in match.groups())
    index = start + 1
    while index < len(lines) and (old > 0 or new > 0 or lines[index].startswith('\\')):
        line = lines[index]
        kind = line[:1]
        if kind == '\\':
            pass
        elif kind in (' ', ''):
            old, new = old - 1, new - 1
        elif kind == '-':
            old -= 1
        elif kind == '+':
            new -= 1
            entry['added'] += len(line[1:].encode('utf-8')) + 1
        else:
            break
        index += 1
    return index - 1


def header_line(entry, line):
    """Record the paths, modes, binary sizes and problems one diff header line names."""
    match = PATH_LINE_RE.match(line)
    if match:
        path = diff_path(match.group(1))
        if path is not None:
            entry['paths'].add(path)
        return
    mode = MODE_RE.match(line)
    if mode and (mode.group(1) or mode.group(2)) in SPECIAL_MODES:
        entry['problems'].append(SPECIAL_MODES[mode.group(1) or mode.group(2)])
    size = BINARY_SIZE_RE.match(line)
    if size:
        entry['added'] = max(entry['added'], int(size.group(1)))
    if line.startswith('Binary files '):
        entry['problems'].append('binary change without patch data')


def diff_entries(text):
    """One entry per changed file: {'paths', 'added' bytes, 'problems', 'header' path}."""
    lines = text.split('\n')
    # Git diffs open every file with `diff --git`; a plain unified diff opens one with a ---/+++ pair.
    plain = not any(line.startswith('diff --git ') for line in lines)
    entries, entry, index = [], None, 0
    while index < len(lines):
        line = lines[index]
        if line.startswith('diff --git ') or (plain and line.startswith('--- ') and index + 1 < len(lines) and
                                              lines[index + 1].startswith('+++ ')):
            entry = dict(paths=set(), added=0, problems=[], header=None if plain else same_path_header(line))
            entries.append(entry)
            if plain:
                header_line(entry, line)
        elif line.startswith('@@') and entry is not None:
            index = skip_hunk(lines, index, entry)
        elif entry is not None:
            header_line(entry, line)
        index += 1
    return entries


def inspect_cloud_diff(text, max_file_bytes):
    """{'paths': sorted changed paths, 'problems': reasons the diff must not be applied}. Symlinks, submodule
    pointers, unsafe paths, files adding more than max_file_bytes and binary changes without data are problems."""
    paths_found, problems = set(), []
    entries = diff_entries(text)
    for entry in entries:
        names = entry['paths'] or ({entry['header']} if entry['header'] else set())
        label = ', '.join(sorted(names)) or '<unnamed>'
        if not names:
            problems.append('a diff section names no path')
        for path in sorted(names):
            if unsafe_diff_path(path):
                problems.append('{}: unsafe path'.format(display_name(path)[:200]))
        problems += ['{}: {}'.format(display_name(label)[:200], problem) for problem in entry['problems']]
        if entry['added'] > max_file_bytes:
            problems.append('{}: {} bytes added (max {}; config codex_cloud.max_file_bytes)'.format(
                display_name(label)[:200], entry['added'], max_file_bytes))
        paths_found |= names
    if not entries:
        problems.append('empty diff: Codex Cloud returned no file changes')
    return dict(paths=sorted(paths_found), problems=problems)


def cloud_task(known, tid, command):
    task = known.get(tid)
    if task is None:
        unknown_task(known, tid)
    refuse_imported(tid, task, command)
    if task.get('executor') != CODEX_CLOUD:
        fail('{} is a {} task; {} handles codex-cloud tasks only'.format(tid, task.get('executor') or '-', command))
    return task


def collect_cloud_diff(root, a):
    """codex-cloud-collect: save the ready task's diff (untrusted) with its sha256, list paths, warn, never apply."""
    known, stamp = snapshot(root)
    task = cloud_task(known, a.id, 'codex-cloud-collect')
    if task.get('status') != 'done' or not task.get('job'):
        fail('{0} is {1}; collect needs a ready (done) codex-cloud task with a task id: xq.py poll --id {0}'.format(
            a.id, task.get('status')))
    attempt = ['--attempt', str(a.attempt)] if a.attempt else []
    result = runner.run(['codex', 'cloud', 'diff', task['job'], *attempt], cwd=str(root),
                        timeout=CODEX_CLOUD_DIFF_TIMEOUT)
    if result.returncode:
        fail('codex cloud diff {} failed (exit {}): {}; nothing recorded'.format(
            task['job'], result.returncode, short_reason(result.stderr or result.stdout)))
    name = a.id + ('.attempt{}'.format(a.attempt) if a.attempt else '') + '.diff'
    saved, digest = write_cloud_file(root, name, result.stdout)
    limit = config(root).get('codex_cloud', {}).get('max_file_bytes', CODEX_CLOUD_MAX_FILE_BYTES)
    found = inspect_cloud_diff(result.stdout, limit)
    brief = task_brief(root, task)
    sensitive = [path for path in found['paths'] if sensitive_path(path, a.id, brief)]
    append_checked(root, [dict(event='seen', id=a.id, cloud_diff=saved, cloud_diff_sha256=digest,
                               cloud_diff_attempt=a.attempt, cloud_diff_paths=found['paths'][:500],
                               cloud_diff_problems=found['problems'][:50], cloud_diff_sensitive=sensitive[:50])], stamp)
    print('{}: collected {} (sha256 {}, {} path(s): {})'.format(a.id, saved, digest[:12], len(found['paths']),
                                                              listed_paths(found['paths'])))
    print_sensitive([sensitive_warning(path) for path in sensitive], a.id + ': ')
    for problem in found['problems'][:20]:
        print('PROBLEM {}: {}'.format(a.id, problem))
    if found['problems']:
        print('{}: the diff is kept for inspection and is never applied; reject this attempt or collect another '
              '(--attempt N)'.format(a.id))
        return 1
    print('Next: inspect the untrusted diff ({}) before any test, then xq.py codex-cloud-apply --id {} '
          '[--worktree <absolute path>]'.format(saved, a.id))
    return 0


def recorded_diff(root, task):
    """The collected diff's path after re-checking its sha256 and recorded problems."""
    if not task.get('cloud_diff') or not task.get('cloud_diff_sha256'):
        fail('{0} has no collected diff; run xq.py codex-cloud-collect --id {0} first'.format(task['id']))
    if task.get('cloud_diff_problems'):
        fail('{} collected diff has {} problem(s) ({}); it is never applied'.format(
            task['id'], len(task['cloud_diff_problems']), listed_paths(task['cloud_diff_problems'], 3)))
    path = root / task['cloud_diff']
    try:
        with paths.safe_open(path, os.O_RDONLY, 'rb') as stream:
            digest = hashlib.sha256(stream.read()).hexdigest()
    except OSError as exc:
        fail('cannot read the collected diff {}: {}'.format(task['cloud_diff'], exc))
    if digest != task['cloud_diff_sha256']:
        fail('{} changed since codex-cloud-collect (sha256 {} != recorded {}); collect it again'.format(
            task['cloud_diff'], digest[:12], task['cloud_diff_sha256'][:12]))
    return path, digest


def apply_target(root, a, base):
    """The worktree to apply in: an existing clean checkout at base, or a new one created at base."""
    target, branch = task_worktree_target(root, config(root).get('worktree', {}), a.id)
    path = Path(a.worktree) if a.worktree else target
    if not path.is_absolute():
        fail('--worktree must be an absolute path')
    if os.path.lexists(str(path)):
        checkout = str(path.resolve())
        same_repository(root, checkout)
        head = worktree_git(checkout, 'rev-parse', 'HEAD').strip()
        dirty = worktree_git(checkout, 'status', '--porcelain', '--untracked-files=all').strip()
        if head != base or dirty:
            fail('worktree {} must be clean at the recorded base {} (HEAD {}{}); pass a new --worktree path'.format(
                display_name(checkout), short(base), short(head), ', uncommitted changes' if dirty else ''))
        return checkout
    if not runner.run(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/' + branch], cwd=str(root)).returncode:
        fail('branch {} already exists; pass --worktree <existing clean checkout at {}>'.format(branch, short(base)))
    worktree_git(root, 'worktree', 'add', '-b', branch, str(path), base, timeout=600)
    return str(path.resolve())


def apply_cloud_diff(root, a):
    """codex-cloud-apply (under the ledger lock): re-check the sha256, git apply -3 in a worktree at the base."""
    task = require_task(root, a, ('done',), 'codex-cloud-apply')
    cloud_task({a.id: task}, a.id, 'codex-cloud-apply')
    diff, digest = recorded_diff(root, task)
    checkout = apply_target(root, a, task['base'])
    result = runner.run(['git', *WORKTREE_GIT_CONFIG, 'apply', '--3way', '--whitespace=nowarn', str(diff)],
                        cwd=checkout, env=worktree_env())
    if result.returncode:
        fail('git apply -3 failed in {}: {}; the worktree is left for inspection'.format(
            display_name(checkout), short_reason(result.stderr, 400)))
    append(root, dict(event='seen', id=a.id, worktree=checkout, cloud_applied_sha256=digest))
    wt = shlex.quote(checkout)
    print('{}: applied {} in {} at base {} (staged, not committed)'.format(a.id, task['cloud_diff'], checkout,
                                                                         short(task['base'])))
    print('Next: git -C {0} diff --cached; run the brief\'s checks yourself; commit the named files; then xq.py '
          'verify --id {1} --by <reader> --verdict pass --head "$(git -C {0} rev-parse HEAD)" --evidence "..."'.format(
              wt, a.id))
    return 0
