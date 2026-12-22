"""Codex Cloud deliveries (ADAPTERS): collect the untrusted diff of a finished task (recorded base to the head of the
branch it pushed), inspect it, and apply it for the lead with git apply -3 in a fresh worktree at the recorded base,
never automatically.

Git is the parser of record: `git apply --numstat --summary -z` reads the exact bytes (writing nothing), and its
paths and modes must agree with xq's own parse. After applying, the staged modes and paths are checked again."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shlex

from ..core import paths, repo
from ..core.config import config
from ..core.ledger import append, append_checked, snapshot
from ..core.repo import ancestor, same_worktree, task_brief
from ..core.review import print_sensitive, sensitive_path, sensitive_warning
from ..core.state import refuse_imported, require_task, unknown_task
from ..core.util import display_name, fail, listed_paths, short, short_reason
from ..core.worktree import task_worktree_target
from ..port import runner
from ..port.runner import worktree_env, worktree_git, WORKTREE_GIT_CONFIG
from .codex_cloud_batch import CODEX_CLOUD
from .codex_cloud_session import write_cloud_file


# Fixed output whatever the user's git config says: no external diff or textconv, a/ and b/ prefixes, and submodule
# changes as gitlink sections the inspection refuses (diff.submodule=log would hide them from it).
BRANCH_DIFF_OPTIONS = ('--binary', '--full-index', '--no-color', '--no-ext-diff', '--no-textconv', '--no-relative',
                       '--submodule=short', '--ignore-submodules=none', '--src-prefix=a/', '--dst-prefix=b/')
CODEX_CLOUD_MAX_FILE_BYTES = 1 << 20  # per changed file; config codex_cloud.max_file_bytes overrides it
CODEX_CLOUD_DIFF_TIMEOUT = 120
CODEX_CLOUD_APPLY_TIMEOUT = 900  # git apply --3way in a fresh worktree; a killed apply leaves only that worktree
FILE_TYPE_MASK, REFUSED_TYPES = 0o170000, {0o120000: 'symlink', 0o160000: 'submodule pointer'}
SUMMARY_MODE_RE = re.compile(r'\bmode (?:change )?([0-7]+)(?: => ([0-7]+))?')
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
            if line.startswith(('rename from ', 'copy from ')):
                entry['sources'].add(path)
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
    """One entry per diff section: {'paths', 'added' bytes, 'problems', 'header' path}."""
    lines = text.split('\n')
    # Git diffs open every file with `diff --git`; a plain unified diff opens one with a ---/+++ pair.
    plain = not any(line.startswith('diff --git ') for line in lines)
    entries, entry, index = [], None, 0
    while index < len(lines):
        line = lines[index]
        if line.startswith('diff --git ') or (plain and line.startswith('--- ') and index + 1 < len(lines) and
                                              lines[index + 1].startswith('+++ ')):
            entry = dict(paths=set(), sources=set(), added=0, problems=[],
                         header=None if plain else same_path_header(line))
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
    paths_found, sources, problems = set(), set(), []
    added_by_path = {}
    entries = diff_entries(text)
    lines = text.split('\n')
    first = next((i for i, line in enumerate(lines) if line.startswith('diff --git ')), None)
    if first and any(line.strip() for line in lines[:first]):
        problems.append('content before the first `diff --git` header (git would apply a patch hidden there)')
    for entry in entries:
        names = entry['paths'] or ({entry['header']} if entry['header'] else set())
        label = ', '.join(sorted(names)) or '<unnamed>'
        if not names:
            problems.append('a diff section names no path')
        for path in sorted(names):
            if unsafe_diff_path(path):
                problems.append('{}: unsafe path'.format(display_name(path)[:200]))
            added_by_path[path] = added_by_path.get(path, 0) + entry['added']
        problems += ['{}: {}'.format(display_name(label)[:200], problem) for problem in entry['problems']]
        paths_found |= names
        sources |= entry['sources']
    for path, added in sorted(added_by_path.items()):
        if added > max_file_bytes:
            problems.append('{}: {} bytes added (max {}; config codex_cloud.max_file_bytes)'.format(
                display_name(path)[:200], added, max_file_bytes))
    if not entries:
        problems.append('empty diff: Codex Cloud returned no file changes')
    return dict(paths=sorted(paths_found), problems=problems, sources=sorted(sources))


def refused_mode(value):
    """'symlink' or 'submodule pointer' for an octal mode string whose file type git would create, else None."""
    return REFUSED_TYPES.get(int(value, 8) & FILE_TYPE_MASK) if value else None


def numstat_paths(output):
    """(paths, summary text) of `git apply --numstat --summary -z` output: NUL-terminated `added<TAB>deleted<TAB>path`
    records (a rename's empty path is followed by its two names), then newline-terminated summary lines."""
    paths, position = [], 0
    while position < len(output) and output[position] in '0123456789-':
        end = output.find('\0', position)
        if end < 0:
            break
        record = output[position:end].split('\t', 2)
        position = end + 1
        if len(record) == 3 and record[2]:
            paths.append(record[2])
        elif len(record) == 3:
            for _ in range(2):
                end = output.find('\0', position)
                paths.append(output[position:end if end >= 0 else len(output)])
                position = end + 1 if end >= 0 else len(output)
    return paths, output[position:]


def git_patch_findings(root, data):
    """(paths, problems) git reads from these exact bytes; nothing is written. Problems: git cannot parse it, a
    symlink or submodule-pointer mode in any form git accepts, an unsafe path."""
    result = runner.run_input(['git', 'apply', '--numstat', '--summary', '-z', '-'], data, cwd=str(root),
                              timeout=CODEX_CLOUD_DIFF_TIMEOUT)
    if result.returncode:
        return [], ['git cannot parse the diff: ' + short_reason(result.stderr or result.stdout, 300)]
    paths, summary = numstat_paths(result.stdout)
    problems = ['{}: unsafe path (git)'.format(display_name(path)[:200]) for path in paths if unsafe_diff_path(path)]
    for line in summary.splitlines():
        for mode in (value for match in SUMMARY_MODE_RE.finditer(line) for value in match.groups()):
            if refused_mode(mode):
                problems.append('{} (git: {})'.format(refused_mode(mode), display_name(line.strip())[:200]))
    return paths, problems


def diff_findings(root, data, limit):
    """{'paths', 'problems'} from xq's parse and git's of the same bytes, which must name the same paths."""
    found = inspect_cloud_diff(data.decode('utf-8', errors='replace'), limit)
    git_paths, git_problems = git_patch_findings(root, data)
    problems = found['problems'] + git_problems
    unseen = sorted(set(git_paths) - set(found['paths']))
    missing = sorted(set(found['paths']) - set(git_paths) - set(found.get('sources', ())))
    if unseen:
        problems.append('git would change paths xq did not parse: ' + listed_paths(unseen))
    if missing and git_paths:
        problems.append('xq parsed paths git would not change: ' + listed_paths(missing))
    return dict(paths=found['paths'], problems=problems)


def cloud_task(known, tid, command):
    task = known.get(tid)
    if task is None:
        unknown_task(known, tid)
    refuse_imported(tid, task, command)
    if task.get('executor') != CODEX_CLOUD:
        fail('{} is a {} task; {} handles codex-cloud tasks only'.format(tid, task.get('executor') or '-', command))
    if task.get('pasted'):
        fail('{} is a pasted run on {}: its delivery is that branch, collected with xq.py cloud-collect --branch {}; '
             '{} handles submitted tasks only'.format(tid, display_name(str(task.get('branch'))),
                                                      display_name(str(task.get('branch'))), command))
    return task


def branch_diff(root, task):
    """The exact bytes of the diff from the recorded base to the delivery branch, fetched now; the branch must still
    be at the head poll recorded and contain the base."""
    tid, branch = task['id'], task['cloud_branch']
    head = repo.fetch_branch(branch, root)
    if head != task['cloud_head']:
        fail('{}: origin branch {} moved to {} after the task finished at {}; nothing recorded (inspect who pushed, '
             'then reject the attempt or assign a fresh id)'.format(tid, branch, short(head),
                                                                    short(task['cloud_head'])))
    if not ancestor(task['base'], head, root):
        fail('{}: origin branch {} ({}) does not contain the recorded base {}; nothing recorded (reject this '
             'attempt)'.format(tid, branch, short(head), short(task['base'])))
    result = runner.run_bytes(['git', 'diff', *BRANCH_DIFF_OPTIONS, task['base'], head, '--'], cwd=str(root),
                              timeout=CODEX_CLOUD_DIFF_TIMEOUT)
    if result.returncode:
        fail('git diff of {} failed (exit {}): {}; nothing recorded'.format(branch, result.returncode,
                                                                           short_reason(result.stderr)))
    return result.stdout


def collect_cloud_diff(root, a):
    """codex-cloud-collect: save the done task's diff (untrusted) with its sha256, list paths, warn, never apply."""
    known, stamp = snapshot(root)
    task = cloud_task(known, a.id, 'codex-cloud-collect')
    if task.get('status') != 'done':
        fail('{0} is {1}; collect needs a done codex-cloud task: xq.py poll --id {0}'.format(a.id, task.get('status')))
    if not (task.get('cloud_branch') and task.get('cloud_head') and task.get('base')):
        fail('{0} has no delivery branch recorded by poll (finished by hand, or submitted before codex exec --cloud); '
             'take its work from Codex web under a fresh id'.format(a.id))
    if task.get('cloud_applied_sha256') and not a.recollect:
        fail('{0}: a collected diff was already applied in {1}; pass --recollect to collect again (the next pass '
             'then needs the new diff applied)'.format(a.id, display_name(str(task.get('worktree')))))
    data = branch_diff(root, task)
    saved, digest = write_cloud_file(root, a.id + '.diff', data)
    limit = config(root).get('codex_cloud', {}).get('max_file_bytes', CODEX_CLOUD_MAX_FILE_BYTES)
    found = diff_findings(root, data, limit)
    brief = task_brief(root, task)
    sensitive = [path for path in found['paths'] if sensitive_path(path, a.id, brief)]
    append_checked(root, [dict(event='seen', id=a.id, cloud_diff=saved, cloud_diff_sha256=digest,
                               cloud_diff_head=task['cloud_head'], cloud_diff_paths=found['paths'][:500],
                               cloud_diff_problems=found['problems'][:50], cloud_diff_sensitive=sensitive[:50])], stamp)
    print('{}: collected {} (sha256 {}, {} path(s): {})'.format(a.id, saved, digest[:12], len(found['paths']),
                                                              listed_paths(found['paths'])))
    print_sensitive([sensitive_warning(path) for path in sensitive], a.id + ': ')
    for problem in found['problems'][:20]:
        print('PROBLEM {}: {}'.format(a.id, problem))
    if found['problems']:
        print('{}: the diff is kept for inspection and is never applied; reject this attempt'.format(a.id))
        return 1
    print('Next: inspect the untrusted diff ({}) before any test, then xq.py codex-cloud-apply --id {} '
          '[--worktree <absolute path>]'.format(saved, a.id))
    return 0


def recorded_diff(root, task):
    """The collected diff's bytes (read once) and sha256 after re-checking the sha256 and recorded problems."""
    if not task.get('cloud_diff') or not task.get('cloud_diff_sha256'):
        fail('{0} has no collected diff; run xq.py codex-cloud-collect --id {0} first'.format(task['id']))
    if task.get('cloud_diff_problems'):
        fail('{} collected diff has {} problem(s) ({}); it is never applied'.format(
            task['id'], len(task['cloud_diff_problems']), listed_paths(task['cloud_diff_problems'], 3)))
    path = root / task['cloud_diff']
    try:
        with paths.safe_open(path, os.O_RDONLY, 'rb') as stream:
            data = stream.read()
    except OSError as exc:
        fail('cannot read the collected diff {}: {}'.format(task['cloud_diff'], exc))
    digest = hashlib.sha256(data).hexdigest()
    if digest != task['cloud_diff_sha256']:
        fail('{} changed since codex-cloud-collect (sha256 {} != recorded {}); collect it again'.format(
            task['cloud_diff'], digest[:12], task['cloud_diff_sha256'][:12]))
    return data, digest


def cloud_apply_branch(root, branch, digest):
    """A diff-specific, unused branch; an identical recollect or a hash-prefix collision gets a numeric suffix."""
    stem, number = branch + '-' + digest[:12], 1
    while True:
        candidate = stem if number == 1 else stem + '-' + str(number)
        result = runner.run(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/' + candidate], cwd=str(root))
        if result.returncode == 1:
            return candidate
        if result.returncode:
            fail('cannot check apply branch {}: {}'.format(candidate, short_reason(result.stderr)))
        number += 1


def apply_target(root, a, base, digest):
    """(checkout, branch) freshly created at base, outside the primary checkout and never at an existing path."""
    target, branch = task_worktree_target(root, config(root).get('worktree', {}), a.id)
    path = Path(a.worktree) if a.worktree else target
    if not path.is_absolute():
        fail('--worktree must be an absolute path')
    path = path.parent.resolve() / path.name
    if same_worktree(str(path), str(root)) or root.resolve() in path.resolve().parents:
        fail('codex-cloud-apply never applies in or under the primary checkout {}; omit --worktree or name a new path'.format(
            display_name(str(root))))
    if os.path.lexists(str(path)):
        fail('{} exists; codex-cloud-apply applies only into a fresh worktree it creates at the recorded base: '
             'pass a new --worktree path'.format(display_name(str(path))))
    branch = cloud_apply_branch(root, branch, digest)
    worktree_git(root, 'worktree', 'add', '-b', branch, str(path), base, timeout=600)
    return str(path.resolve()), branch


def cleanup_cloud_apply(root, tid, checkout, branch):
    """Remove only this apply's fresh worktree and branch; record leftovers if Git refuses cleanup."""
    for args in (('worktree', 'remove', '--force', '--', checkout), ('branch', '-D', '--', branch)):
        result = runner.run(['git', *WORKTREE_GIT_CONFIG, *args], cwd=str(root), env=worktree_env(), timeout=600)
        if result.returncode:
            error = short_reason(result.stderr or result.stdout, 400)
            append(root, dict(event='seen', id=tid, worktree=checkout, cloud_applied_sha256=None,
                              cloud_applied_branch=None,
                              cloud_apply_cleanup=dict(worktree=checkout, branch=branch, error=error)))
            print('PROBLEM {}: apply cleanup failed: {}; worktree and branch recorded for cleanup'.format(tid, error))
            return
    print('{}: removed refused apply worktree {} and branch {}'.format(tid, display_name(checkout), branch))


def staged_problems(checkout, base, allowed):
    """Symlink/submodule modes and paths outside the collected set in what the apply staged (base vs index)."""
    output = worktree_git(checkout, 'diff', '--cached', '--raw', '-z', '--no-renames', base)
    fields, problems = output.split('\0'), []
    for meta, path in zip(fields[::2], fields[1::2]):
        modes = meta.lstrip(':').split()[:2]
        kind = next((refused_mode(mode) for mode in modes if refused_mode(mode)), None)
        if kind:
            problems.append('{}: staged as a {}'.format(display_name(path)[:200], kind))
        if path not in allowed:
            problems.append('{}: staged but not in the collected diff'.format(display_name(path)[:200]))
    return problems


def apply_cloud_diff(root, a):
    """codex-cloud-apply (under the ledger lock): re-check the sha256, git apply -3 in a worktree at the base."""
    task = require_task(root, a, ('done',), 'codex-cloud-apply')
    cloud_task({a.id: task}, a.id, 'codex-cloud-apply')
    data, digest = recorded_diff(root, task)
    limit = config(root).get('codex_cloud', {}).get('max_file_bytes', CODEX_CLOUD_MAX_FILE_BYTES)
    found = diff_findings(root, data, limit)  # The same bytes git applies below, checked again.
    if found['problems']:
        fail('{} collected diff has problem(s): {}; it is never applied'.format(
            a.id, listed_paths(found['problems'], 3)))
    checkout, branch = apply_target(root, a, task['base'], digest)
    try:
        result = runner.run_input(['git', *WORKTREE_GIT_CONFIG, 'apply', '--3way', '--whitespace=nowarn', '-'], data,
                                  cwd=checkout, env=worktree_env(), timeout=CODEX_CLOUD_APPLY_TIMEOUT)
        if result.returncode:
            fail('git apply -3 failed in {}: {}'.format(display_name(checkout), short_reason(result.stderr, 400)))
        staged = staged_problems(checkout, task['base'], set(found['paths']))
        if staged:
            fail('{}: refused after git apply in {}: {}'.format(a.id, display_name(checkout), listed_paths(staged, 5)))
    except BaseException:
        cleanup_cloud_apply(root, a.id, checkout, branch)
        raise
    append(root, dict(event='seen', id=a.id, worktree=checkout, cloud_applied_sha256=digest, cloud_applied_branch=branch))
    wt = shlex.quote(checkout)
    print('{}: applied {} in {} at base {} (staged, not committed)'.format(a.id, task['cloud_diff'], checkout,
                                                                         short(task['base'])))
    print('Next: git -C {0} diff --cached; run the brief\'s checks yourself; commit the named files; then xq.py '
          'verify --id {1} --by <reader> --verdict pass --head "$(git -C {0} rev-parse HEAD)" --evidence "..."'.format(
              wt, a.id))
    return 0
