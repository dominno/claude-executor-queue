"""Best-effort diagnostic lookup for an explicit failed finish without a supplied summary."""

from pathlib import Path

from ..port import runner
from .agy_sync import agy_failed_summary
from .codex_poll import CodexPoll, codex_failed_summary, codex_poll_worktree, query_codex_status


def failed_finish_summary(root, task):
    """Read diagnostics without polling/mutating the task; an unavailable executor never prevents finish."""
    if task.get('executor') == 'agy':
        return agy_failed_summary(root / '.agy-bridge/results' / (task['id'] + '.md'), phase='manual agy finish')
    if task.get('executor') == 'codex' and task.get('job') and task.get('worktree'):
        try:
            poll = CodexPoll(root, explicit=False, quiet=True, notes=None)
            checkout = codex_poll_worktree(poll.root_common, task['worktree'])
            if checkout:
                status, args, env, _, detail = query_codex_status(
                    poll.candidates(task), task['job'], checkout, task.get('codex_state_root'))
                stderr = ''
                if args is not None:
                    result = runner.run(args + ['result', task['job'], '--cwd', checkout], env=env)
                    stderr = result.stderr
                return codex_failed_summary(checkout, detail, detail.get('phase') or status, stderr)
        except (OSError, ValueError):
            pass
    logs = [Path(task['result'])] if task.get('result') else []
    return runner.failed_log_summary(phase=task.get('codex_phase') or 'unavailable (manual failed finish)', logs=logs)
