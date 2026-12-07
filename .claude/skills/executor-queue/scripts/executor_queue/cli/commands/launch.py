"""launch: worktree, preflight, compose, start and assign of one task in a single command (executors that launch)."""

import argparse
from pathlib import Path
import shlex

from ...core import ledger
from ...core.config import config
from ...core.state import valid_id
from ...core.util import display_name, fail
from ...core.worktree import task_worktree_target
from ...port.adapter import ADAPTERS
from .setup import (assign_brief, assign_lint, check_assign_id, composed_prompt_path, preflight_check, record_assign,
                    write_composed_prompt)
from .worktree import create_worktree


def launch_checks(root, a):
    """The refusals assign would give, checked before anything is created or started (assign checks again under
    the ledger lock). Returns the absolute brief path."""
    if not ADAPTERS[a.executor].launches:
        fail('{} is not launched by xq; start it yourself, then xq.py assign'.format(a.executor))
    valid_id(a.id)
    brief = assign_brief(a, root)
    rows = ledger.events(root)
    previous = check_assign_id(a, rows, ledger.state(root, rows=rows))
    if (previous.get('status') in ('done', 'failed', 'blocked') and not previous.get('closed') and
            not previous.get('verdict') and not a.force):
        fail(a.id + ' is finished but unverified; verify it, launch a fresh id with --follows ' + a.id +
             ', or use --force')
    assign_lint(root, brief, a.force)
    return brief


def launch_worktree(root, a):
    """(worktree path, created now): --worktree as given, else a new config worktree.dir/<id>."""
    if a.worktree:
        path = Path(a.worktree)
        if not path.is_absolute() or not path.is_dir():
            fail('--worktree "{}" must be an existing absolute directory'.format(display_name(a.worktree)[:200]))
        return path.resolve(), False
    if a.dry_run:
        path, branch = task_worktree_target(root, config(root).get('worktree', {}), a.id)
        path = path.resolve()
        print('would create worktree: {} (branch {})'.format(path, branch))
        return path, False
    return create_worktree(root, a.id, a.brief, a.base, a.full), True


def recorded_assign(a, brief, worktree, prompt, job):
    """The assign record of the launched job (lint already ran in launch_checks)."""
    return argparse.Namespace(id=a.id, executor=a.executor, brief=str(brief), note=a.note, follows=a.follows,
                              job=job, worktree=str(worktree), read_only=False, model=a.model, effort=a.effort,
                              queued=False, force=a.force, prompt=str(prompt), linted=True,
                              state_root=getattr(a, 'state_root', None))


def assign_command(a, brief, worktree, prompt, job):
    parts = ['python3', 'xq.py', 'assign', '--id', a.id, '--executor', a.executor, '--brief', str(brief),
             '--job', job, '--worktree', str(worktree), '--prompt', str(prompt), '--effort', a.effort]
    return ' '.join(shlex.quote(part) for part in parts + (['--model', a.model] if a.model else []))


def cmd_launch(a):
    root = ledger.repo_root()
    brief = launch_checks(root, a)
    worktree, created = launch_worktree(root, a)
    kept = '; worktree {} kept: rerun launch with --worktree {}'.format(worktree, shlex.quote(str(worktree))) \
        if created else ''
    if preflight_check(root, a.executor, None if a.dry_run else str(worktree), prune=not a.dry_run):
        fail('launch refused by preflight' + kept)
    out = composed_prompt_path(root, a.out or '.agents/review/{}.prompt.md'.format(a.id))
    if a.dry_run:
        print('would compose: ' + str(out))
        ADAPTERS[a.executor].launch(root, a, worktree, out, dry_run=True)
        print('dry run: nothing created, started or recorded')
        return 0
    try:
        prompt = write_composed_prompt(root, brief, out, a.context)
    except SystemExit as exc:
        raise SystemExit(str(exc) + kept) from None
    job = ADAPTERS[a.executor].launch(root, a, worktree, prompt)
    try:
        code = record_assign(recorded_assign(a, brief, worktree, prompt, job))
    except SystemExit as exc:
        raise SystemExit('{}; job {} is running: once fixed, record it with: {}'.format(
            exc, job, assign_command(a, brief, worktree, prompt, job))) from None
    print('launched {}: {} job {} in {}'.format(a.id, a.executor, job, worktree))
    return code
