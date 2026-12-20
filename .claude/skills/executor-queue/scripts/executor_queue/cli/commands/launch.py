"""launch: worktree, preflight, compose, start and assign of one task in a single command (executors that launch)."""

import argparse
from pathlib import Path
import shlex

from ...core import ledger
from ...core.config import config
from ...core.state import valid_id
from ...core.util import fail
from ...core.worktree import task_worktree_target
from ...adapters.agy_implement import implement_dry_run, implement_start, shown_command
from ...port.adapter import ADAPTERS
from .setup import (assign_brief, assign_lint, check_assign_id, check_verified_before_reassign, composed_prompt_path,
                    worktree_argument, preflight_check, record_assign, write_composed_prompt)
from .worktree import create_worktree


def launch_checks(root, a):
    """The refusals assign would give, checked before anything is created or started (assign checks again under
    the ledger lock). Returns the absolute brief path."""
    if not ADAPTERS[a.executor].launches:
        fail('{} is not launched by xq; start it yourself, then xq.py assign'.format(a.executor))
    valid_id(a.id)
    refusal = launch_paths_refusal(root, a)
    if refusal:
        fail(refusal)
    brief = assign_brief(a, root)
    rows = ledger.events(root)
    previous = check_assign_id(a, rows, ledger.state(root, rows=rows))
    check_verified_before_reassign(a, previous, 'launch a fresh id with --follows {}, or use --force'.format(a.id))
    assign_lint(root, brief, a.force)
    return brief


def within(base, path):
    base, path = Path(base).resolve(), Path(path).resolve()
    return path == base or base in path.parents


def launch_paths_refusal(root, a):
    """launch writes only in the repository and beside it, so a narrow sandbox exception for it stays narrow: the
    composed prompt inside the repository as *.prompt.md, a new worktree in a sibling folder named after the repository
    (<parent>/<repo>*/<id>, e.g. the default ../<repo>-worktrees); other layouts: xq.py worktree, then --worktree."""
    if a.out and not (within(root, composed_prompt_path(root, a.out)) and a.out.casefold().endswith('.prompt.md')):
        return '--out must be a *.prompt.md path inside the repository'
    if not a.worktree and ADAPTERS[a.executor].worktree_delivery:
        path, _ = task_worktree_target(root, config(root).get('worktree', {}), a.id)
        folder = path.resolve().parent
        if folder.parent != root.resolve().parent or not folder.name.startswith(root.name) or folder == root.resolve():
            return ('worktree.dir must place task worktrees beside the repository, in {}/{}*/; launch would create {} '
                    '(create it with xq.py worktree, then launch --worktree)'.format(root.parent, root.name,
                                                                                    path.resolve()))
    return None


def launch_worktree(root, a):
    """(worktree path, created now): --worktree as given, else a new config worktree.dir/<id>."""
    if a.worktree:
        return worktree_argument(a.worktree), False
    if a.dry_run:
        path, branch = task_worktree_target(root, config(root).get('worktree', {}), a.id)
        path = path.resolve()
        print('would create worktree: {} (branch {})'.format(path, branch))
        return path, False
    return create_worktree(root, a.id, a.brief, a.base, a.full), True


def recorded_assign(a, brief, worktree, prompt, job, queued=False):
    """The assign record of the launched job (lint already ran in launch_checks)."""
    return argparse.Namespace(id=a.id, executor=a.executor, brief=str(brief), note=a.note, follows=a.follows,
                              job=job, worktree=str(worktree) if worktree else None, read_only=False, model=a.model,
                              effort=a.effort, queued=queued, force=a.force, prompt=str(prompt) if prompt else None,
                              linted=True, state_root=getattr(a, 'state_root', None))


def assign_command(a, brief, worktree, prompt, job):
    parts = ['python3', 'xq.py', 'assign', '--id', a.id, '--executor', a.executor, '--brief', str(brief),
             '--job', job, '--worktree', str(worktree), '--prompt', str(prompt), '--effort', a.effort]
    return ' '.join(shlex.quote(part) for part in parts + (['--model', a.model] if a.model else []))


def cmd_launch(a):
    root = ledger.repo_root()
    brief = launch_checks(root, a)
    if ADAPTERS[a.executor].worktree_delivery:
        return launch_in_worktree(root, a, brief)
    if getattr(a, 'implement', False):
        return launch_implement_job(root, a, brief)
    return launch_queued_job(root, a, brief)


def launch_queued_job(root, a, brief):
    """An executor without a worktree (agy): stage its job, preflight, promote the assignment, then run. With a
    runner/watcher active, staging sends at once, so preflight and the running assign come first."""
    adapter = ADAPTERS[a.executor]
    if a.worktree or a.context or a.out or a.effort or a.model or a.base or a.full:
        fail('--worktree, --context, --out, --effort, --model, --base and --full apply only to an executor with a '
             'worktree (codex); an agy model or timeout goes in the job file')
    adapter.stage_launch(root, a, dry_run=True)  # validate the job (and show what it sends) before anything else
    model = getattr(a, 'job_model', None)
    refusals = [] if a.dry_run else adapter.preflight_refusals(root, model)
    if refusals:  # a model the executor does not list fails every job: refuse before the job is queued
        fail('launch refused: {}; nothing was recorded or added'.format('; '.join(refusals)))
    if a.dry_run:
        preflight_check(root, a.executor, prune=False, model=model)
        adapter.launch(root, a, None, None, dry_run=True)
        print('dry run: nothing added, started or recorded')
        return 0
    watcher = adapter.runner_note(root)
    previous = ledger.state(root).get(a.id, {})
    if not watcher and previous.get('status') != 'queued':
        record_assign(recorded_assign(a, brief, None, None, None, queued=True))
    if not watcher:
        adapter.stage_launch(root, a)
    if preflight_check(root, a.executor, model=model):
        fail('launch refused by preflight; {} stays queued: rerun launch later'.format(a.id))
    code = record_assign(recorded_assign(a, brief, None, None, None))
    if watcher:
        adapter.stage_launch(root, a)
    runs = adapter.launch(root, a, None, None)
    print('launched {}: {} {}; next: xq.py poll --id {} --wait'.format(
        a.id, a.executor, 'run by ' + runs if runs else 'queued, not run (--no-run)', a.id))
    return code


def launch_implement_job(root, a, brief):
    """agy --implement: bridge dry run, preflight (load, slots, model), start the implementation job, then assign
    with its job id (nothing is recorded before the job exists, so a refusal leaves no trace to clean up)."""
    if a.job_file or a.no_run or a.context or a.out or a.effort or a.base or a.full:
        fail('--job-file, --no-run, --context, --out, --effort, --base and --full do not apply to launch --implement '
             '(the brief is the task; its Acceptance Files: are the inputs and scope)')
    worktree = worktree_argument(a.worktree) if a.worktree else None
    source = worktree or root
    command = implement_dry_run(root, a, brief, source)
    if preflight_check(root, a.executor, prune=not a.dry_run, model=a.model):
        fail('launch refused by preflight; nothing was started or recorded')
    if a.dry_run:
        print('would run: ' + shown_command([part for part in command if part != '--dry-run']))
        print('dry run: nothing started or recorded')
        return 0
    ADAPTERS[a.executor].check_assign_artifacts(root, a, ledger.state(root).get(a.id, {}))
    job = implement_start(root, a, brief, source)
    record = recorded_assign(a, brief, worktree, None, None)
    record.implement_job = job
    try:
        code = record_assign(record)
    except SystemExit as exc:
        raise SystemExit('{}; agy implement job {} is running but not recorded: cancel it (agy-bridge jobs cancel {}) '
                         'before a relaunch'.format(exc, job, job)) from None
    print('launched {}: agy implement job {}{}; next: xq.py poll --id {} --wait'.format(
        a.id, job, ' (snapshot of {})'.format(worktree) if worktree else '', a.id))
    return code


def launch_in_worktree(root, a, brief):
    """Codex: worktree, preflight, composed prompt, start, assign."""
    if getattr(a, 'implement', False):
        fail('--implement applies only to --executor agy')
    if a.job_file or a.no_run:
        fail('--job-file and --no-run apply only to an executor without a worktree (agy)')
    a.effort = a.effort or 'medium'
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
