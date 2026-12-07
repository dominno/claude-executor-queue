"""Codex launch (ADAPTERS): start one companion background task in a task worktree and return its job id."""

import json
import os
from pathlib import Path
import shlex

from ..core.state import JOB_RE
from ..core.util import display_name, fail
from ..port import discovery, runner

LAUNCH_TIMEOUT = 120
# Claude Code keeps the Codex plugin's job state here; /codex:status and the companion share it.
PLUGIN_DATA = 'plugins/data/codex-openai-codex'


def companion_state_root():
    """CLAUDE_PLUGIN_DATA for the launch: the caller's value, else the Codex plugin's Claude Code data directory
    when it exists (so /codex:status sees the job), else None (the companion's TMPDIR fallback)."""
    current = os.environ.get('CLAUDE_PLUGIN_DATA')
    if current:
        return current
    config_dir = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').expanduser()
    candidate = config_dir / PLUGIN_DATA
    return str(candidate) if candidate.is_dir() else None


def codex_launch_command(companion, a, worktree, prompt):
    command = ['node', companion, 'task', '--background', '--json', '--write', '--cwd', str(worktree),
               '--effort', a.effort]
    if a.model:
        command += ['--model', a.model]
    return command + ['--prompt-file', str(prompt)]


def launched_job(result):
    """The jobId of a background launch's JSON payload, or None."""
    if result.returncode != 0:
        return None
    try:
        job = json.loads(result.stdout).get('jobId')
    except (ValueError, AttributeError):
        return None
    return job if isinstance(job, str) and JOB_RE.fullmatch(job) and not job.startswith('-') else None


def codex_launch(root, a, worktree, prompt, dry_run=False):
    """Run `codex-companion task --background --json --write` in the worktree; returns the job id. A failed or
    unreadable launch is uncertain: the job may exist, so it is never retried here."""
    companion = discovery.plugin_binary('codex', project=root)
    if not companion:
        fail('Codex plugin not found; run xq.py doctor --need codex')
    command = codex_launch_command(companion, a, worktree, prompt)
    state_root = companion_state_root()
    a.state_root = state_root
    shown = ('CLAUDE_PLUGIN_DATA=' + shlex.quote(state_root) + ' ' if state_root else '') + ' '.join(
        shlex.quote(part) for part in command)
    if dry_run:
        print('would run: ' + shown)
        return None
    env = dict(os.environ, CLAUDE_PLUGIN_DATA=state_root) if state_root else None
    result = runner.run(command, cwd=str(worktree), timeout=LAUNCH_TIMEOUT, env=env, stdin_null=True)
    job = launched_job(result)
    if job is None:
        detail = display_name((result.stderr or result.stdout or '').strip()[-400:]) or 'no output'
        fail('Codex launch uncertain (exit {}): {}; a job may exist: check `node {} status --cwd {} --json` and '
             'reconcile before launching {} again'.format(result.returncode, detail, shlex.quote(companion),
                                                           shlex.quote(str(worktree)), a.id))
    return job
