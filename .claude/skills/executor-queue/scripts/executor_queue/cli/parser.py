"""The argparse parser: every subcommand with its options, help text and handler (set as fn)."""

import argparse
import math

from .. import VERSION
from ..core.util import DURATION_RE, EXECUTORS, LOCAL_EXECUTOR_LIMITS, TASK_STATES
from ..port.adapter import ADAPTERS
from .commands.executors import (cmd_agy_sync, cmd_cloud_collect, cmd_cloud_envelope, cmd_codex_cloud_apply,
                                 cmd_codex_cloud_collect, cmd_codex_cloud_smoke, cmd_poll)
from .commands.gate import cmd_gate_commit
from .commands.launch import cmd_launch
from .commands.read import cmd_events, cmd_hook, cmd_pause, cmd_status
from .commands.record import cmd_ack, cmd_close, cmd_finish, cmd_merge, cmd_verify
from .commands.maintenance import cmd_prune
from .commands.worktree import cmd_worktree
from .commands.setup import cmd_assign, cmd_brief_lint, cmd_compose, cmd_import, cmd_init, cmd_preflight, doctor


def positive_hours(value):
    try:
        hours = float(value)
    except ValueError:
        hours = 0
    if not math.isfinite(hours) or hours <= 0:
        raise argparse.ArgumentTypeError('must be a finite positive number of hours')
    return hours


def acknowledgement_hours(value):
    hours = positive_hours(value)
    if hours > 8760:
        raise argparse.ArgumentTypeError('must be at most 8760 hours')
    return hours


def prune_idle_hours(value):
    try:
        hours = float(value)
    except ValueError:
        hours = -1
    if not math.isfinite(hours) or hours < 0:
        raise argparse.ArgumentTypeError('must be a finite nonnegative number of hours')
    return hours


STATUS_FIELDS = ('state', 'review_base', 'base', 'head', 'verified_head', 'worktree', 'job')


def parse_duration(value):
    match = DURATION_RE.fullmatch(value.strip())
    seconds = float(match.group(1)) * {'': 1, 's': 1, 'm': 60, 'h': 3600}[match.group(2)] if match else None
    if seconds is None or not math.isfinite(seconds):
        raise argparse.ArgumentTypeError('use a duration such as 30s, 10m or 1h')
    return seconds


def wait_timeout(value):
    seconds = parse_duration(value)
    if not 0 < seconds <= 24 * 3600:
        raise argparse.ArgumentTypeError('must be greater than 0 and at most 24h')
    return seconds


def wait_interval(value):
    seconds = parse_duration(value)
    if not 5 <= seconds <= 24 * 3600:
        raise argparse.ArgumentTypeError('must be at least 5s and at most 24h')
    return seconds


# The top-level --help description.
DESCRIPTION = """Offline executor ledger (stdlib, Python 3.8+).

Use the project's own ledger/queue when it already has one. xq records work and never
sends files, commits, pushes, merges or invents tasks. It starts an executor only when
you ask it to: launch (Codex: worktree, preflight, compose, start, assign; agy: queue and run a job),
assign --executor codex-cloud --submit (codex exec --cloud) and cloud-envelope --submit (claude --cloud).
poll and doctor query installed tools; cloud commands fetch refs from the configured origin.
"""

EXIT_CODES = '''exit codes:
  0  success (status/poll/collect found nothing needing attention)
  1  refused or failed: an "xq: ..." message, preflight refused, doctor MISSING,
     or poll/agy-sync/cloud-collect reported a PROBLEM
  2  usage error, or hook found work needing attention (Stop hook blocks)
  3  poll --wait timed out before the task reached a terminal state'''


def add_setup_commands(command, task_id):
    """doctor, preflight, init and assign."""
    s = command('doctor', 'check git, ignores, plugins, executor auth and the Codex default model', doctor)
    s.add_argument('--need', help='comma-separated executors to check: codex,agy,cloud,codex-cloud (default: all)')
    s.add_argument('--offline', action='store_true', help='run local checks without executor authentication probes')
    s = command('worktree', 'create a task worktree with an optional cone sparse checkout', cmd_worktree)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--brief', required=True, help='brief path, relative to the primary checkout or absolute')
    s.add_argument('--base', help='starting ref (default: config main, otherwise main)')
    s.add_argument('--full', action='store_true', help='use a full checkout even with worktree.sparse_base configured')
    s = command('preflight', 'check load, disk and running executor counts before a launch', cmd_preflight)
    s.add_argument('--executor', choices=tuple(LOCAL_EXECUTOR_LIMITS), required=True, help='executor about to be launched')
    s.add_argument('--worktree', help='absolute worktree about to be launched (Codex): also check its base is not '
                                      'behind the default branch (config stale_base)')
    s.add_argument('--model', help='agy: model to check (default: config agy.model); refused unless `agy models` lists it')
    add_launch_command(command, task_id)
    s = command('init', 'create .agents/ and exclude private ledger state', cmd_init)
    s.add_argument('--local', action='store_true', help='also exclude briefs/status (disables cloud handoff)')
    s = command('import', 'import an external append-only JSONL ledger as read-only history', cmd_import)
    s.add_argument('--from', dest='source', required=True, help='JSONL ledger to import (one event per line)')
    s.add_argument('--map', help='JSON mapping xq fields to source keys, e.g. {"id": "task_id", "status": "state", '
                   '"status_values": {"ok": "done"}}; default: config "import_map"')
    s.add_argument('--dry-run', action='store_true', help='report what would be imported; write nothing')
    s = command('assign', 'record a launched (or --queued backlog) task', cmd_assign)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--executor', choices=EXECUTORS, required=True, help='executor running the task')
    s.add_argument('--brief', help='brief path, relative to the primary checkout or absolute (required; --pasted '
                                   'reuses the queued task\'s brief)')
    s.add_argument('--note', help='free-text note')
    s.add_argument('--follows', help='earlier attempt (same executor and worktree) this one fixes; the sensitive-path '
                                     'review then also covers its commits')
    s.add_argument('--job', help='Codex companion job id (requires --worktree), or external read-only run id')
    s.add_argument('--worktree', help='absolute Codex worktree; its HEAD is recorded as the assignment base')
    s.add_argument('--read-only', action='store_true', help='record an output-only run without a worktree or '
                   'commit; verify records the checker and evidence without delivery checks')
    s.add_argument('--model', help='model passed to the executor (recorded, not enforced)')
    s.add_argument('--effort', help='reasoning effort passed to the executor (recorded, not enforced)')
    s.add_argument('--queued', action='store_true', help='record backlog only; promote with a later assign')
    s.add_argument('--force', action='store_true', help='start a new attempt over unverified finished work; also '
                                                         'bypasses an enforced brief_lint or stale_base refusal')
    s.add_argument('--prompt', help='composed prompt file actually launched (from compose); records prompt_sha256')
    s.add_argument('--submit', action='store_true', help='codex-cloud: submit the task now with codex exec --cloud '
                   '(without it, the task is recorded as queued backlog)')
    s.add_argument('--dry-run', action='store_true', help='codex-cloud: print the exact codex exec --cloud command and '
                   'the composed prompt path; record and submit nothing')
    s.add_argument('--pasted', action='store_true', help='codex-cloud: the user pasted the prompt into Codex web by '
                   'hand; moves the queued task to running (needs --branch; submits nothing)')
    s.add_argument('--branch', help='with --pasted: the codex/ branch the pasted run pushes (codex/cloud-batch-NN)')
    s = command('brief-lint', 'check a brief: one Result:, final ## Acceptance with Files:/Checks:/Notes:, '
                'configured restricted words and header fields', cmd_brief_lint)
    s.add_argument('--brief', required=True, help='brief path, relative to the primary checkout or absolute')
    s.add_argument('--enforce', action='store_true', help='exit 1 on warnings too')
    s.add_argument('--json', action='store_true', help='emit versioned JSON')
    s = command('compose', 'write the launch prompt: configured context_files, then the brief', cmd_compose)
    s.add_argument('--brief', required=True, help='brief path, relative to the primary checkout or absolute')
    s.add_argument('--out', help='output path (default .agents/review/<brief stem>.prompt.md); never xq state or '
                   'config, and an existing file only when it is a *.prompt.md')
    s.add_argument('--context', action='append', metavar='FILE',
                   help='repo-relative file for this task only, added after the configured context_files '
                        '(repeatable; same rules: no absolute path, "..", symlink or missing file)')


CODEX_EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh')


def add_launch_command(command, task_id):
    """launch: worktree, preflight, compose, start and assign in one step."""
    s = command('launch', 'start a task and record it: Codex (worktree, preflight, compose, start, assign) or agy '
                '(job dry run, queued assign, queue add, preflight, promote, detached queue run)', cmd_launch)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--brief', required=True, help='brief path, relative to the primary checkout or absolute')
    s.add_argument('--executor', default='codex', choices=tuple(n for n, ad in ADAPTERS.items() if ad.launches),
                   help='executor to start (default: codex)')
    s.add_argument('--effort', choices=CODEX_EFFORTS, help='Codex reasoning effort (default: medium)')
    s.add_argument('--model', help='model passed to the executor (default: the executor\'s own default)')
    s.add_argument('--worktree', help='existing absolute worktree to use instead of creating config worktree.dir/<id>')
    s.add_argument('--base', help='starting ref of a new worktree (default: config main, otherwise main)')
    s.add_argument('--full', action='store_true', help='new worktree: full checkout even with worktree.sparse_base')
    s.add_argument('--context', action='append', metavar='FILE', help='repo-relative file for this task only, '
                   'composed after the configured context_files (repeatable)')
    s.add_argument('--out', help='composed prompt path, a *.prompt.md inside the repository (default .agents/review/<id>.prompt.md)')
    s.add_argument('--follows', help='earlier attempt (same executor and worktree) this one fixes')
    s.add_argument('--note', help='free-text note')
    s.add_argument('--force', action='store_true', help='as assign --force: new attempt over unverified finished work, '
                   'bypass an enforced brief_lint or stale_base refusal (recorded in the ledger)')
    s.add_argument('--job-file', help='agy: the agy-bridge job JSON (name = the task id, task, files; optional '
                   'timeout, e.g. "15m")')
    s.add_argument('--implement', action='store_true', help='agy: start an agy-bridge implementation job from the '
                   'brief (Acceptance Files: become --file/--glob inputs and --write-dir scope; the brief is the task) '
                   'instead of a queue --job-file; --worktree is the folder it snapshots (default: the primary checkout)')
    s.add_argument('--no-run', action='store_true', help='agy: add the job and promote the task, but start no queue '
                   'run (run it yourself or let a watcher send it)')
    s.add_argument('--dry-run', action='store_true', help='run the checks and print the plan and exact commands '
                   '(Codex: worktree and prompt path; agy: the files the job sends); create, start and record nothing')


def add_record_commands(command, task_id, force):
    """finish, verify, merge, ack and close: verdicts and outcomes the lead records."""
    s = command('gate-commit', 'pre-commit gate: refuse an incoming merge head without a pass verdict', cmd_gate_commit)
    s.add_argument('--allow', metavar='REASON', help='bypass the merge gate with a nonempty reason, recorded as '
                   'an override event in the ledger')
    s = command('finish', 'record the actual result of a running task', cmd_finish)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--force', action='store_true', help=force)
    s.add_argument('--status', required=True, choices=('done', 'failed', 'blocked'), help='actual outcome')
    s.add_argument('--summary', help='actual result summary (max 2000 characters)')
    s.add_argument('--head', help='reviewed Codex commit for forced reconciliation')
    s = command('verify', 'record a reader verdict on finished work (read-only runs need no head)', cmd_verify)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--force', action='store_true', help=force)
    s.add_argument('--reason', help='required with --force: 1–300 characters, single line')
    s.add_argument('--by', required=True, help='reader who checked the work; superseded: merged replacement task id')
    s.add_argument('--verdict', required=True, choices=('pass', 'fixes', 'reject', 'superseded'),
                   help='pass needs a done task; superseded closes fixes/reject work replaced by a merged task')
    s.add_argument('--head', help='Codex: the reviewed, committed worktree commit (required for pass)')
    s.add_argument('--evidence', default='', help='checks actually run and what they showed (required except superseded)')
    s.add_argument('--ack-sensitive', action='store_true',
                   help='Codex pass: confirm you inspected the listed SENSITIVE paths (agent, hook, CI, manifest, '
                        'symlink changes); recorded in the ledger')
    s.add_argument('--accept-scope', metavar='REASON',
                   help='pass: accept changed paths outside the brief\'s declared Files (needed when scope_check is '
                        'enforce); recorded as scope_accepted with the out_of_scope list')
    s = command('merge', 'record an integration already performed in Git', cmd_merge)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--force', action='store_true', help=force)
    s.add_argument('--reason', help='required with --force: 1–300 characters, single line')
    s.add_argument('--commit', required=True, help='resulting merge commit on the default branch')
    s.add_argument('--main', help='default branch when origin/HEAD is unset and config has no "main"')
    s = command('ack', 'acknowledge long-running work so the hook stops flagging it', cmd_ack)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--hours', type=acknowledgement_hours, default=4, help='acknowledge for this many hours')
    s.set_defaults(force=False)
    s = command('close', 'retire a ledger entry', cmd_close)
    s.add_argument('--id', required=True, help=task_id)
    s.add_argument('--reason', required=True, help='dropped | rejected | superseded-by:<id> (assign <id> first)')
    s.add_argument('--force', action='store_true', help=force)


def add_read_commands(command):
    """status, hook and pause: reading the ledger and steering the Stop hook."""
    s = command('status', 'read recorded task status without contacting executors', cmd_status)
    s.description = ('Read this repository’s ledger. Provider observations are recorded evidence. '
                     'Text columns show ID, executor, state, verdict, reader, merge commit and flags.')
    s.add_argument('--id', help='show one exact task ID with its recorded worktree, base, review_base, job, head, '
                                'verified_head and brief (exit 1 for an unknown id)')
    s.add_argument('--executor', choices=EXECUTORS, help='show tasks for this executor')
    s.add_argument('--state', choices=TASK_STATES, help='filter the recorded ledger state')
    s.add_argument('--open', action='store_true', help='show tasks that still need attention')
    s.add_argument('--stale-hours', type=positive_hours, default=4, help='mark running tasks stale after this many hours')
    s.add_argument('--json', action='store_true', help='emit versioned JSON with task metadata')
    s.add_argument('--field', choices=STATUS_FIELDS,
                   help='with --id: print one recorded value bare, for shell use (state is the recorded ledger '
                        'state; review_base falls back to base, the start of the reviewed range)')
    s = command('events', 'print the recorded ledger events, batch envelopes expanded', cmd_events)
    s.add_argument('--id', help='only the events of this exact task id')
    s.add_argument('--json', action='store_true', help='emit versioned JSON {"schema_version": 1, "events": [...]}')
    s = command('hook', 'Stop hook: flag unverified, stale or idle work (exit 2)', cmd_hook)
    s.add_argument('--stale-hours', type=positive_hours, default=4, help='flag running tasks older than this')
    s = command('pause', 'pause idle/stale enforcement for an executor', cmd_pause)
    s.add_argument('--executor', choices=EXECUTORS, required=True, help='executor to pause or resume')
    s.add_argument('--resume', action='store_true', help='resume instead of pausing')
    s = command('prune', 'report safe merged worktree cleanup decisions and write a JSON receipt', cmd_prune)
    s.add_argument('--execute', action='store_true', help='remove eligible worktrees; keep their branches')
    s.add_argument('--min-idle-hours', type=prune_idle_hours, help='override prune.idle_hours (default 12)')


def add_executor_commands(command):
    """poll, agy-sync and the cloud commands, which consult executors."""
    s = command('poll', 'refresh recorded Codex jobs and local agy artifacts (codex-cloud: only with --executor or '
                '--id, which ask its thread)', cmd_poll)
    s.add_argument('--id', help='refresh just this recorded task. Use cloud-collect for Cloud.')
    s.add_argument('--executor', choices=tuple(name for name, adapter in ADAPTERS.items() if not adapter.poll_refusal),
                   help='refresh only this executor')
    s.add_argument('--wait', action='store_true',
                   help='with --id: re-poll until the task is done/failed/blocked, a PROBLEM, or --timeout')
    s.add_argument('--timeout', type=wait_timeout, default=None,
                   help='--wait limit such as 30s, 9m or 1h (default 9m, below the 10-minute Bash tool limit; '
                        'max 24h; exit 3 on timeout, then repeat)')
    s.add_argument('--interval', type=wait_interval, default=None,
                   help='--wait re-poll interval (default 30s, min 5s)')
    s = command('agy-sync', 'import locally available agy artifacts', cmd_agy_sync)
    s.add_argument('--delegate-exit', help='<id>=<exit code> of a plain delegate without a queue archive')
    s.add_argument('--out', help='absolute result path of that delegate')
    s = command('cloud-envelope', 'pin a pushed brief and base, record cloud tasks, print the /goal envelope',
                cmd_cloud_envelope)
    s.add_argument('--brief', help='tracked, pushed batch brief with ## <id> sections')
    s.add_argument('--tasks', required=True, nargs='+', help='task ids in execution order')
    s.add_argument('--branch', help='bind the batch to this claude/ session branch')
    s.add_argument('--main', help='branch holding the pushed brief (default: config main or origin/HEAD)')
    s.add_argument('--reprint', action='store_true', help='print a recorded envelope again without reassigning')
    s.add_argument('--submit', action='store_true', help='start the web session now with claude --cloud (needs --go; '
                   'run it on the main branch, level with origin) and record its URL')
    s.add_argument('--go', metavar='WORDS', help='with --submit: the user\'s exact words authorizing this batch and its '
                   'push; quoted to the session and recorded')
    s.add_argument('--dry-run', action='store_true', help='check and print what --submit would run; record and start '
                   'nothing')
    s = command('codex-cloud-smoke', 'write a read-only cloud diagnostic prompt; never submits or records a task',
                cmd_codex_cloud_smoke)
    s.add_argument('--out', help='prompt output file (default: .agents/review/codex-cloud-smoke.prompt.md)')
    s = command('codex-cloud-collect', 'fetch a done codex-cloud task\'s branch, save its diff (untrusted) with its '
                'sha256, list its paths and problems; never applies it', cmd_codex_cloud_collect)
    s.add_argument('--id', required=True, help='codex-cloud task id')
    s.add_argument('--recollect', action='store_true', help='collect again although a collected diff was already '
                   'applied (the next pass then needs the new diff applied)')
    s = command('codex-cloud-apply', 'git apply -3 a collected codex-cloud diff (sha256 re-checked) in a worktree at '
                'the recorded base; never commits', cmd_codex_cloud_apply)
    s.add_argument('--id', required=True, help='codex-cloud task id')
    s.add_argument('--worktree', help='absolute path: an existing clean checkout at the base, or where to create one '
                                      '(default: config worktree.dir/<id>, branch worktree.branch_prefix + id)')
    s.set_defaults(force=False)
    s = command('cloud-collect', 'fetch and import published cloud reports', cmd_cloud_collect)
    s.add_argument('--branch', help='claude/ session branch to fetch, or the codex/ branch of a pasted codex-cloud '
                                    'run')
    s.add_argument('--discover', action='store_true', help="discover and collect origin's claude/* branches")
    s.add_argument('--batch', help='only collect this batch')
    s.add_argument('--main', help='default branch when origin/HEAD is unset and config has no "main"')


def build_parser():
    p = argparse.ArgumentParser(prog='xq', description=DESCRIPTION, epilog=EXIT_CODES,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--version', action='version', version='%(prog)s ' + VERSION)
    sub = p.add_subparsers(dest='cmd', required=True, metavar='command')
    task_id = 'task id (1-120 ASCII letters/digits/._-)'
    force = 'explicit reconciliation: skip order/delivery checks (recorded in the ledger)'

    def command(name, text, fn, **options):
        parser = sub.add_parser(name, help=text, description=text, epilog=EXIT_CODES,
                                formatter_class=argparse.RawDescriptionHelpFormatter, **options)
        parser.set_defaults(fn=fn)
        return parser

    add_setup_commands(command, task_id)
    add_record_commands(command, task_id, force)
    add_read_commands(command)
    add_executor_commands(command)
    return p
