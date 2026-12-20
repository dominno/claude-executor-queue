"""agy implement (ADAPTERS): start an agy-bridge implementation job from a brief and import its final phase.

`xq.py launch --executor agy --implement` maps the brief's ## Acceptance Files: to the bridge's inputs (existing files
as --file, globs and directories as --glob) and its --write-dir scope, runs `agy-bridge implement --dry-run`, then
starts the job and records its id as the assign event's job (implement: true). `xq.py poll` reads `agy-bridge jobs
show <job>` and records the finish: ready/verified (and applying/applied) are a delivery to review; checks_failed,
no_changes, timed_out, failed, quota, auth_required and canceled are failures; interrupted stays open (resumable).
"""

import json
import shlex

from ..core import ledger
from ..core.brief import BriefModel, placeholder, read_brief_text
from ..core.config import config
from ..core.ledger import executor_observation, snapshot
from ..core.util import display_name, fail
from ..port import discovery, runner
from .agy_models import agy_configured_model

GLOB_CHARS = ('*', '?', '[')
IMPLEMENT_RUNNING = ('prepared', 'queued', 'running', 'checking', 'cancel_requested')
IMPLEMENT_DELIVERED = ('ready', 'verified', 'applying', 'applied')
IMPLEMENT_FAILED = ('checks_failed', 'no_changes', 'timed_out', 'failed', 'quota', 'auth_required', 'canceled')
IMPLEMENT_TIMEOUT = 120
IMPLEMENT_JOB_LEN = 32


def implement_bridge(root):
    bridge = discovery.plugin_binary('agy', project=root)
    if not bridge:
        fail('agy-bridge not found; run xq.py doctor --need agy')
    return discovery.bridge_command(bridge)


def declared_brief_files(brief):
    """The brief's ## Acceptance Files: items, placeholders such as "none" dropped; refuses a brief without any."""
    files = [item for item in BriefModel(read_brief_text(brief)).files() if not placeholder(item)]
    if not files:
        fail('launch --implement needs the paths or globs the job may change in the brief\'s final "## Acceptance" '
             'Files: ({} names none)'.format(brief))
    return files


def static_folder(parts):
    """The directory parts of a glob before its first wildcard part."""
    folder = []
    for part in parts[:-1]:
        if any(ch in part for ch in GLOB_CHARS):
            break
        folder.append(part)
    return '/'.join(folder)


def collapse_folders(folders):
    """Drop folders inside another listed folder; '.' (the whole repository) replaces every other one."""
    if '.' in folders:
        return ['.']
    kept = []
    for folder in sorted(folders, key=lambda value: (value.count('/'), value)):
        if not any(folder == other or folder.startswith(other + '/') for other in kept):
            kept.append(folder)
    return sorted(kept)


def implement_inputs(source, declared):
    """(bridge input arguments, write dirs, warnings) for the declared Files: items, checked against source (the
    snapshot folder). Existing files are sent with --file; globs and directories with --glob and become write dirs;
    a path that does not exist yet (a new file) makes its folder a write dir. With no write dir only the sent files
    may change; once there is one, the sent files' folders are write dirs too (else they could not change)."""
    args, folders, parents, warnings = [], set(), set(), []
    for item in declared:
        path = item.strip().rstrip('/')
        parts = [part for part in path.split('/') if part not in ('', '.')]
        if not parts or path.startswith(('/', '~')) or '..' in parts or '\\' in path:
            fail('Files: "{}" must be a repo-relative path or glob'.format(display_name(item)[:120]))
        path = '/'.join(parts)
        parent = '/'.join(parts[:-1]) or '.'
        if any(ch in path for ch in GLOB_CHARS):
            folder = static_folder(parts)
            if not folder:
                fail('Files: glob "{}" has no directory before its first wildcard; name a directory so the job '
                     'gets a narrow --write-dir'.format(display_name(path)[:120]))
            args += ['--glob', path]
            folders.add(folder)
        elif (source / path).is_dir():
            args += ['--glob', path + '/**']
            folders.add(path)
        elif (source / path).is_file():
            args += ['--file', path]
            parents.add(parent)
        else:
            folders.add(parent)
    if folders:
        folders |= parents
    dirs = collapse_folders(folders) if folders else []
    if dirs == ['.']:
        warnings.append('a root-level new file or glob folder widens --write-dir to the whole repository')
    return args, dirs, warnings


def implement_command(root, a, brief, source, dry_run):
    """The exact `agy-bridge implement` argv for this brief (the brief text is the task)."""
    args, dirs, warnings = implement_inputs(source, declared_brief_files(brief))
    for warning in warnings:
        print('WARN ' + warning)
    command = implement_bridge(root) + ['implement', '-C', str(source)] + args
    for folder in dirs:
        command += ['--write-dir', folder]
    model = agy_configured_model(root, a.model)
    if model:
        command += ['--model', model]
    profile = config(root).get('agy', {}).get('profile')
    if profile:
        command += ['--profile', profile]
    if dry_run:
        command.append('--dry-run')
    return command + ['--', read_brief_text(brief).strip()]


def shown_command(command):
    """The command line without the task text (the brief), for messages."""
    cut = command.index('--') if '--' in command else len(command)
    return ' '.join(shlex.quote(part) for part in command[:cut]) + ' -- <brief text>'


def implement_dry_run(root, a, brief, source):
    """Run the bridge dry run (validates inputs, scope and task; prints the files it would send); refuse on failure."""
    command = implement_command(root, a, brief, source, dry_run=True)
    result = runner.run(command, cwd=str(root), timeout=IMPLEMENT_TIMEOUT, stdin_null=True)
    output = (result.stdout + result.stderr).strip()
    if output:
        print(output)
    if result.returncode:
        fail('agy-bridge implement --dry-run refused {} (exit {}); nothing was started or recorded'.format(
            a.id, result.returncode))
    return command


def implement_start(root, a, brief, source):
    """Start the job; returns its 32-hex job id. An unreadable answer is an uncertain launch: nothing is recorded."""
    command = implement_command(root, a, brief, source, dry_run=False)
    result = runner.run(command, cwd=str(root), timeout=IMPLEMENT_TIMEOUT, stdin_null=True)
    job = implement_job_id(result.stdout)
    if result.returncode or not job:
        detail = runner.redact_secrets((result.stderr or result.stdout or '').strip())[-400:]
        fail('agy implement launch uncertain for {} (exit {}{}); nothing recorded: list jobs with {} jobs list -C {} '
             'before a retry'.format(a.id, result.returncode, ': ' + detail if detail else '',
                                     shlex.quote(implement_bridge(root)[-1]), shlex.quote(str(source))))
    return job


def implement_job_id(stdout):
    """The job id from the bridge's last JSON line ({"job_id": ..., "phase": "queued"}), or None."""
    for line in reversed((stdout or '').strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        job = data.get('job_id') if isinstance(data, dict) else None
        if isinstance(job, str) and len(job) == IMPLEMENT_JOB_LEN and all(c in '0123456789abcdef' for c in job):
            return job
        return None
    return None


def implement_show(root, job):
    """(jobs show JSON, None) or (None, reason)."""
    result = runner.run(implement_bridge(root) + ['jobs', 'show', job], cwd=str(root), timeout=60, stdin_null=True)
    if result.returncode:
        reason = runner.redact_secrets((result.stderr or result.stdout or '').strip())[-300:]
        return None, 'jobs show exited {}{}'.format(result.returncode, ': ' + reason if reason else '')
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return None, 'jobs show printed no JSON'
    if not isinstance(data, dict) or not isinstance(data.get('phase'), str):
        return None, 'jobs show gave no phase'
    return data, None


def implement_summary(job, data, worktree):
    """The finish summary for a final phase (at most 2,000 characters)."""
    phase = data['phase']
    if phase in IMPLEMENT_DELIVERED:
        sha = data.get('patch_sha256') if isinstance(data.get('patch_sha256'), str) else '<patch_sha256>'
        text = ('Unverified agy implement job {} {} (check {}): review agy-bridge jobs patch {} --raw, then jobs apply '
                '{} --sha256 {}{}'.format(job, phase, 'not configured' if phase == 'ready' else 'exit {}'.format(
                    data.get('check_exit')), job, job, sha, ' in ' + worktree if worktree else ''))
        if data.get('check_inputs_changed'):
            text += '; WARN check inputs changed by the agent: ' + ', '.join(map(str, data['check_inputs_changed']))
        return runner.redact_secrets(text)[:2000]
    detail = runner.redact_secrets(str(data.get('detail') or '').strip())
    heading = 'agy implement job {} {} (bridge exit {})'.format(job, phase, data.get('bridge_exit'))
    return (heading + ('\n' + detail[-(1990 - len(heading)):] if detail else ''))[:2000]


def implement_task_row(root, tid, t, observe):
    """(finish row or None, problem) for one running agy implement task."""
    job = t.get('job')
    data, reason = implement_show(root, job)
    if data is None:
        print('PROBLEM {}: agy implement job {}: {}'.format(tid, job, reason))
        observe(tid, 'unavailable')
        return None, True
    phase = data['phase']
    if phase in IMPLEMENT_RUNNING:
        observe(tid, 'running', 'agy implement job {} {}'.format(job, phase))
        return None, False
    if phase == 'interrupted':
        observe(tid, 'unknown', 'agy implement job {} interrupted (worker exited): resume it with agy-bridge jobs '
                                'resume {}, or cancel and close the task'.format(job, job), always=True)
        return None, False
    if phase not in IMPLEMENT_DELIVERED + IMPLEMENT_FAILED:
        print('PROBLEM {}: agy implement job {} has unknown phase {!r}'.format(tid, job, display_name(phase)[:40]))
        observe(tid, 'unavailable')
        return None, True
    status = 'done' if phase in IMPLEMENT_DELIVERED else 'failed'
    row = dict(event='finish', id=tid, status=status, summary=implement_summary(job, data, t.get('worktree')),
               agy_phase=phase, observation=executor_observation('agy', status))
    for key in ('patch_sha256', 'check_exit'):
        if data.get(key) is not None:
            row[key] = data[key]
    if t.get('closed'):
        row['preserve_closed'] = True
    return row, False


def sync_implement(root, *, task_id=None, observe_incomplete=False, changes_only=False):
    """Import the final phase of running agy implement tasks (all, or task_id); 1 when a job could not be read."""
    known, stamp = snapshot(root)
    rows, problem = [], False

    def observe(tid, status, detail=None, always=False):
        unchanged = (known.get(tid, {}).get('observation') or {}).get('state') == status
        if changes_only and unchanged:
            return
        if task_id is not None or observe_incomplete or always:
            if detail and not changes_only:
                print('{}: {}'.format(tid, detail))
            rows.append(dict(event='observe', id=tid, observation=executor_observation('agy', status)))

    for tid, t in known.items():
        if task_id is not None and tid != task_id:
            continue
        if not implement_task(t) or t.get('status') != 'running':
            continue
        row, failed = implement_task_row(root, tid, t, observe)
        problem = problem or failed
        if row is not None:
            print('{}: agy implement job {} {} -> {}'.format(tid, t['job'], row['agy_phase'], row['status']))
            rows.append(row)
    ledger.append_checked(root, rows, stamp)
    return 1 if problem else 0


def implement_task(task):
    """True for an agy task launched with launch --implement (its job is a bridge implementation job)."""
    return (task.get('executor') == 'agy' and task.get('implement') is True and isinstance(task.get('job'), str)
            and len(task['job']) == IMPLEMENT_JOB_LEN)
