"""agy launch (ADAPTERS): validate, queue and run one agy-bridge job for `xq.py launch --executor agy`."""

import json
from pathlib import Path
import shlex

from ..core.util import display_name, fail
from ..port import discovery, runner
from .agy_sync import agy_runner_active

QUEUE = '.agy-bridge/queue'


def agy_bridge(root):
    bridge = discovery.plugin_binary('agy', project=root)
    if not bridge:
        fail('agy-bridge not found; run xq.py doctor --need agy')
    return discovery.bridge_command(bridge)


def job_file(root, a):
    """The --job-file path; its "name" must equal the task id (agy-bridge files results under the name)."""
    if not a.job_file:
        fail('launch --executor agy needs --job-file <job.json> (name = the task id, task, files)')
    path = Path(a.job_file)
    path = path if path.is_absolute() else root / path
    try:
        name = json.loads(path.read_text(encoding='utf-8')).get('name')
    except (OSError, ValueError, AttributeError) as exc:
        fail('cannot read job file {}: {}'.format(path, exc))
    if name != a.id:
        fail('job file {} has name {!r}; it must equal the task id {}'.format(
            path, display_name(str(name))[:120], a.id))
    return path


def pending_job(root, tid):
    path = root / QUEUE / (tid + '.job')
    return path.is_file() and not path.is_symlink()


def agy_stage(root, a, dry_run):
    """dry_run: `queue add --dry-run` (validates the job and prints the exact files it sends). Otherwise `queue add`,
    skipped when this task's job is already pending (a rerun after a preflight refusal)."""
    path = job_file(root, a)
    others = [] if a.no_run or agy_runner_active(root) is True else other_pending(root, a.id)
    if others:
        message = ('other pending agy jobs would also be sent by queue run: {}; run or cancel them first, or pass '
                   '--no-run'.format(', '.join(others)))
        if not a.dry_run:  # a real launch refuses before anything is recorded or added
            fail(message + '; nothing was recorded or added')
        print('WARN ' + message)
    if not dry_run and pending_job(root, a.id):
        print('{}: job already pending in {}; not added again'.format(a.id, QUEUE))
        return
    command = agy_bridge(root) + ['queue', 'add', str(path), '--repo', str(root)] + (['--dry-run'] if dry_run else [])
    result = runner.run(command, cwd=str(root), timeout=120, stdin_null=True)
    output = (result.stdout + result.stderr).strip()
    if output:
        print(output)
    if result.returncode:
        fail('agy-bridge queue add{} refused {} (exit {}); nothing was sent'.format(
            ' --dry-run' if dry_run else '', path, result.returncode))


def other_pending(root, tid):
    queue = root / QUEUE
    return sorted(p.stem for p in queue.glob('*.job') if p.stem != tid) if queue.is_dir() else []


def agy_run(root, a, dry_run=False):
    """Start `agy-bridge queue run` detached (output in .agy-bridge/queue/launch-<id>.log); returns a label.
    A watcher already sends queued jobs; other pending jobs are never drained without the lead's choice."""
    command = agy_bridge(root) + ['queue', 'run', '--repo', str(root)]
    if dry_run:
        print('would run (detached): ' + ' '.join(shlex.quote(part) for part in command))
        return None
    if agy_runner_active(root) is True:
        return 'the active bridge watcher'
    if a.no_run:
        return None
    log = root / QUEUE / ('launch-' + a.id + '.log')
    pid = runner.spawn_detached(command, log, cwd=str(root))
    return 'queue run pid {} (log {})'.format(pid, log.relative_to(root).as_posix())
