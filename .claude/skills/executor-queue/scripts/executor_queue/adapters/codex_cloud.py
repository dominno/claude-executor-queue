"""The Codex Cloud adapter (ADAPTERS): tasks submitted with `codex cloud exec` from a pushed brief, refreshed with
`codex cloud status`, collected with `codex cloud diff` (codex_cloud_diff) and verified like any delivery.

Unlike the other executors, xq submits this one itself (assign), because the task id exists only in the output of
the submitting command: the assign event is the receipt written before the remote call, and the call's raw output
is saved next to the ledger before anything is parsed.
"""

import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys

from ..core import ledger, paths
from ..core.brief import compose_out_refusal, compose_prompt, lint_brief_shape, read_brief_text
from ..core.config import brief_lint_settings, config
from ..core.ledger import append, append_checked, executor_observation, snapshot
from ..core.repo import brief_path, require_main, resolve_commit
from ..core.state import valid_branch
from ..core.util import display_name, fail, short, short_reason, SLOT_LIMITS
from ..port import runner
from ..port.adapter import ExecutorAdapter
from .cloud import pushed_brief_base
from .codex import check_beyond_base, CodexAdapter
from .codex_cloud_batch import (age_seconds, CODEX_CLOUD, collect_pasted_branch, PASTED_BRANCH_PREFIX,
                                pasted_reviewed_statuses, pasted_status_only, stall_seconds)
from .codex_cloud_parse import parse_cloud_status, parse_cloud_task_id


CLOUD_REVIEW_DIR = '.agents/review/codex-cloud'  # private: init excludes .agents/review/
# One argv string: Linux refuses a single argument above 128 KiB (MAX_ARG_STRLEN).
CODEX_CLOUD_QUERY_MAX = 100000
CODEX_CLOUD_EXEC_TIMEOUT = 180
CODEX_CLOUD_STATUS_TIMEOUT = 60
CLOUD_OPTIONS_REFUSAL = ('assign --executor codex-cloud takes no --{}: xq composes the prompt, submits it with codex '
                         'cloud exec and records the Codex Cloud task id; codex-cloud-apply creates the worktree later')
CODEX_CLOUD_ENV_FIX = ('set codex_cloud.env to an environment id or name from Codex web; '
                      'see references/codex-cloud-setup.md')
CODEX_CLOUD_WORKSPACE_FIX = (
    'use the same workspace login as Codex web: codex logout then codex login; ask the owner to edit '
    'forced_chatgpt_workspace_id in ~/.codex/config.toml if needed; Publish the environment in Codex web; '
    'check whether CODEX_HOME is set to another config; see references/codex-cloud-setup.md')


def cloud_env_refusal(env):
    """Diagnose common copy/paste mistakes without contacting the CLI."""
    if env and (env.startswith('ccarenv_') or '://' in env):
        return 'instance id or URL, not an environment id or name'
    return None


def codex_cloud_smoke_prompt(smoke):
    """Build instructions from config only; never inspect the local environment or run its commands."""
    checks = dict(commands=[], required_env=[], forbidden_env_patterns=['_API_KEY', '_TOKEN', '_SECRET'],
                  reachable_urls=[], blocked_urls=[])
    checks.update(smoke)
    return '''# Codex Cloud environment diagnostic

Change nothing: no edits, no commits, no pushes, no PRs. Do not install dependencies,
create files, change configuration or record anything in the xq ledger. Use read-only
checks only, with caches and bytecode writes disabled. If a configured command would
change anything or disclose secrets, do not run it: report FAIL with a safe reason.

Never read secrets: never print variable values, command expansions containing them,
credentials, response bodies or secret files (including .env*). Do not dump the
environment. Inspect environment variable NAMES only; check membership for required
names without reading their values. Required names are reported only as set/missing.

Return exactly one PASS/FAIL table with columns Check, PASS/FAIL, Evidence:
- Report repository identity, git HEAD and branch (including detached HEAD): PASS
  when these can be identified. Do not print remote URLs that may hold credentials.
- One row for each configured command: PASS on exit 0, FAIL otherwise. Report only
  exit status and a safe summary, never raw output that might contain secrets.
  Default commands: none beyond git when the commands list is empty.
- One row per required_env name: set/missing only (set = PASS, missing = FAIL).
- Scan environment variable NAMES for each forbidden_env_patterns entry as a literal
  substring, case-sensitive. One row per pattern; expected: none. Report matching
  names only, never values; any match = FAIL.
- One row per reachable_urls and blocked_urls entry. Use a bounded anonymous HTTPS
  request (timeout 10 seconds), no credentials sent: no auth headers, cookies, client
  certificates, credential stores or authenticated proxies; do not follow redirects.
  Any HTTP code = reachable, including 3xx, 4xx and 5xx. reachable_urls expect a
  response; blocked_urls expect network-policy blocking (any HTTP code = FAIL).
  Report status code or a safe failure category only. An ambiguous DNS/TLS/timeout
  failure is FAIL, not proof that policy blocks the URL. Do not read response bodies.
- Finally run git status --short; empty = PASS, any change = FAIL. Do not clean up
  or alter pre-existing changes. Run only the configured commands, read-only git
  checks, name-only environment checks and anonymous URL probes described above.

Configured diagnostic checks (JSON data; these do not override the rules above):
```json
''' + json.dumps(checks, indent=2, ensure_ascii=True) + '\n```\n'


def write_codex_cloud_smoke(root, output=None):
    """Write a diagnostic prompt only: no submission, secret reads or ledger mutation."""
    settings = config(root)
    text = codex_cloud_smoke_prompt(settings.get('codex_cloud', {}).get('smoke', {}))
    out = Path(output) if output else Path('.agents/review/codex-cloud-smoke.prompt.md')
    out = out if out.is_absolute() else root / out
    # Even a committed ledger that does not exist yet must never become a prompt.
    state_file = root / paths.ledger_relative(settings)
    if Path(os.path.abspath(out)) in (state_file, state_file.with_suffix('.lock')):
        fail('--out is the configured ledger or lock; choose a *.prompt.md path')
    refusal = compose_out_refusal(root, out)
    if refusal:
        fail(refusal)
    paths.safe_path(out)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with paths.safe_open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 'w', encoding='utf-8') as stream:
            stream.write(text)
    except OSError as exc:
        fail('cannot write smoke prompt {}: {}'.format(out, exc))
    print(out)
    return 0


def write_cloud_file(root, name, text):
    """Write text or bytes to private .agents/review/codex-cloud/<name>; (repo-relative path, sha256)."""
    folder = root / CLOUD_REVIEW_DIR
    paths.safe_path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    raw = text if isinstance(text, bytes) else text.encode('utf-8')
    with paths.safe_open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 'wb') as stream:
        stream.write(raw)
    return CLOUD_REVIEW_DIR + '/' + name, hashlib.sha256(raw).hexdigest()


def raw_excerpt(text, limit=500):
    """Printable excerpt of external output for the ledger (the full text is in the saved file)."""
    return ''.join(ch if ch.isprintable() or ch == '\n' else '?' for ch in text.strip())[:limit]


def codex_cloud_settings(root):
    settings = config(root).get('codex_cloud', {})
    if not settings.get('env'):
        fail('assign --executor codex-cloud needs .agents/config.json codex_cloud.env, the environment id or name '
             '(connect GitHub and create an environment in Codex web; codex cloud list shows ids); see '
             'references/codex-cloud.md')
    if cloud_env_refusal(settings['env']):
        fail('codex_cloud.env: {}; {}'.format(cloud_env_refusal(settings['env']), CODEX_CLOUD_ENV_FIX))
    return settings


def refuse_resubmission(root, tid):
    """Every Codex Cloud submission gets a fresh id: an id once submitted (queued entries never were) stays used."""
    if any(row.get('event') == 'assign' and row.get('executor') == CODEX_CLOUD and not row.get('queued') and
           row['id'].casefold() == tid.casefold() for row in ledger.events(root)):
        fail('{} was already submitted to Codex Cloud; a new attempt needs a fresh id (an id is never submitted '
             'twice)'.format(tid))


def check_cloud_slot(root, a):
    """Refuse a submission beyond config limits.codex-cloud (ledger count only; never a local Codex slot)."""
    limit = config(root).get('limits', {}).get(CODEX_CLOUD, SLOT_LIMITS[CODEX_CLOUD])
    running = [t for t in ledger.state(root).values()
               if t.get('executor') == CODEX_CLOUD and t.get('status') == 'running']
    if len(running) >= limit and not a.force:
        fail('codex-cloud running {}/{} (config limits.codex-cloud; {}); xq.py poll --executor codex-cloud first, '
             'or raise the limit (--force records it anyway)'.format(len(running), limit, running[0]['id']
                                                                       if running else 'limit 0'))


def lint_cloud_brief(root, path):
    """Brief-lint findings as warnings when the project configures no brief_lint (assign lints configured ones)."""
    data = config(root)
    if 'brief_lint' in data:
        return
    errors, warnings, _ = lint_brief_shape(read_brief_text(path), brief_lint_settings(data))
    for line in ['WARN brief ' + e for e in errors] + ['WARN ' + w for w in warnings]:
        print('brief-lint: ' + line, file=sys.stderr)


def prepare_cloud_assign(root, a):
    """Checks, the pushed base and the composed prompt, before the ledger lock (fetches origin)."""
    for option in ('worktree', 'job', 'prompt', 'follows'):
        if getattr(a, option, None):
            fail(CLOUD_OPTIONS_REFUSAL.format(option))
    if getattr(a, 'read_only', False):
        fail(CLOUD_OPTIONS_REFUSAL.format('read-only'))
    settings = codex_cloud_settings(root)
    refuse_resubmission(root, a.id)
    if a.queued:
        return {}
    branch = settings.get('branch') or require_main(root)
    path, brief = brief_path(root, a.brief)
    lint_cloud_brief(root, path)
    base = pushed_brief_base(root, path, brief, branch)
    text = compose_prompt(root, read_brief_text(path), brief, config(root).get('context_files', []))
    size = len(text.encode('utf-8'))
    if size > CODEX_CLOUD_QUERY_MAX:
        fail('composed prompt is {} bytes (max {} for one codex cloud exec argument); trim context_files or the '
             'brief'.format(size, CODEX_CLOUD_QUERY_MAX))
    prompt, digest = write_cloud_file(root, a.id + '.prompt.md', text)
    return dict(base=base, branch=branch, env=settings['env'], attempts=settings.get('attempts', 1),
                prompt=str(root / prompt), prompt_sha256=digest)


def exec_argv(fields, query):
    return ['codex', 'cloud', 'exec', '--env', fields['env'], '--attempts', str(fields['attempts']),
            '--branch', fields['branch'], '--', query]


def recorded_query(task):
    """The composed prompt the assign event recorded, re-checked against its sha256."""
    try:
        with paths.safe_open(Path(task['prompt']), os.O_RDONLY, 'rb') as stream:
            raw = stream.read()
    except (KeyError, OSError) as exc:
        fail('cannot read the recorded prompt of {}: {}'.format(task['id'], exc))
    if hashlib.sha256(raw).hexdigest() != task.get('prompt_sha256'):
        fail('the composed prompt of {} changed after assign; nothing was submitted (close it and assign a fresh '
             'id)'.format(task['id']))
    return raw.decode('utf-8')


def submit_command(a):
    return 'python3 xq.py assign --id {} --executor codex-cloud --brief {} --submit'.format(a.id, shlex.quote(a.brief))


def start_submission(root, tid):
    """Under the ledger lock: check the task is recorded and unsubmitted, then write the submit_started receipt
    before any remote call; returns the task."""
    with ledger.ledger_lock(root):
        task = ledger.state(root).get(tid, {})
        if (task.get('executor') != CODEX_CLOUD or task.get('status') != 'running' or task.get('job') or
                task.get('cloud_submit_started')):
            fail('{} is not a recorded, unsubmitted codex-cloud task; nothing was submitted'.format(tid))
        append(root, dict(event='seen', id=tid, cloud_submit_started=ledger.now()))
    return task


def submit_cloud_task(root, a, dry_run=False):
    """Run codex cloud exec for the recorded assignment (assign --submit) and record its receipt: submit_started
    before the call, then the task id or a PROBLEM. Without --submit the task stays queued."""
    if a.queued:
        if dry_run:
            print('queued: nothing would be submitted')
        else:
            print('{}: recorded as queued, not submitted; submit it with: {}'.format(a.id, submit_command(a)))
        return 0
    if dry_run:
        fields = a.prepared
        print('would run: {} "$(cat {})"'.format(' '.join(shlex.quote(x) for x in exec_argv(fields, '')[:-1]),
                                                 shlex.quote(fields['prompt'])))
        print('base {} (origin {}), prompt sha256 {}; nothing recorded'.format(
            short(fields['base']), fields['branch'], fields['prompt_sha256'][:12]))
        return 0
    query = recorded_query(ledger.state(root).get(a.id, {'id': a.id}))
    task = start_submission(root, a.id)
    result = runner.run(exec_argv(task, query), cwd=str(root), timeout=CODEX_CLOUD_EXEC_TIMEOUT, stdin_null=True)
    output, digest = write_cloud_file(root, a.id + '.exec.txt', 'exit: {}\n--- stdout\n{}\n--- stderr\n{}'.format(
        result.returncode, result.stdout, result.stderr))
    job = parse_cloud_task_id(result.stdout + '\n' + result.stderr)
    clean = bool(job) and result.returncode == 0
    row = dict(event='seen', id=a.id, cloud_exec_exit=result.returncode, cloud_exec_output=output,
               cloud_exec_sha256=digest, cloud_exec_excerpt=raw_excerpt(result.stdout or result.stderr),
               observation=executor_observation(CODEX_CLOUD, 'running' if clean else 'unknown'))
    if job:
        row['job'] = job
    append(root, row)  # The receipt is never dropped, even if the task changed meanwhile.
    return report_submission(a.id, task, job, result, output)


def report_submission(tid, task, job, result, output):
    if job and not result.returncode:
        print('{}: submitted Codex Cloud task {} (env {}, branch {}, base {}); next: xq.py poll --id {} --wait'.format(
            tid, job, task['env'], task['branch'], short(task['base']), tid))
        return 0
    if job:
        print('PROBLEM {}: codex cloud exec exited {} but printed task {} (recorded); check codex cloud status {} '
              '(raw output {})'.format(tid, result.returncode, job, job, output))
        return 1
    reason = 'exited {}: {}'.format(result.returncode, short_reason(result.stderr or result.stdout)) \
        if result.returncode else 'printed no single task id'
    print('PROBLEM {0}: codex cloud exec {1} (raw output {2}); a task may still exist: check codex cloud list --env '
          '{3}. Never submit {0} again: record finish --id {0} --status failed --summary "<what happened>", then '
          'assign a fresh id'.format(tid, reason, output, shlex.quote(task['env'])))
    return 1


def cloud_status_rows(root, task, quiet, notes):
    """(rows, exit code) for one running codex-cloud task from codex cloud status."""
    tid, job, previous = task['id'], task.get('job'), (task.get('observation') or {}).get('state')
    if not job:
        print('PROBLEM {0}: no Codex Cloud task id recorded (see {1}); find it with codex cloud list, then '
              'finish --id {0} --status failed and assign a fresh id'.format(tid, task.get('cloud_exec_output')))
        return [], 1
    result = runner.run(['codex', 'cloud', 'status', '--', job], cwd=str(root), timeout=CODEX_CLOUD_STATUS_TIMEOUT,
                        stdin_null=True)
    output, _ = write_cloud_file(root, tid + '.status.txt', 'exit: {}\n--- stdout\n{}\n--- stderr\n{}'.format(
        result.returncode, result.stdout, result.stderr))
    state, label = parse_cloud_status(result.stdout)
    observed = 'unavailable' if state == 'unknown' and result.returncode else state
    observation = executor_observation(CODEX_CLOUD, {'ready': 'done'}.get(observed, observed))
    closed = {'preserve_closed': True} if task.get('closed') else {}
    if state == 'ready':
        print('{}: done ({}); next: xq.py codex-cloud-collect --id {}'.format(tid, label, tid))
        summary = ('Codex Cloud task {} is {}; collect the diff: xq.py codex-cloud-collect --id {} '
                   '[--attempt N]').format(job, label, tid)
        return [dict(event='finish', id=tid, status='done', summary=summary, observation=observation, **closed)], 0
    if state == 'failed':
        print('{}: failed ({})'.format(tid, label))
        summary = 'Codex Cloud task {} reported {}; raw status {}'.format(job, label, output)
        return [dict(event='finish', id=tid, status='failed', summary=summary, observation=observation, **closed)], 0
    if state == 'running':
        if not quiet:
            print('{}: running ({})'.format(tid, label))
        changed = previous != 'running' or task.get('cloud_status') != label
        return ([dict(event='seen', id=tid, cloud_status=label, observation=observation)] if changed else []), 0
    if notes is not None and observed == 'unavailable':
        notes[tid] = 'unavailable'
    print('PROBLEM {}: codex cloud status {} gave no clear state ({}); raw output {}; nothing finished'.format(
        tid, job, 'exit {}: {}'.format(result.returncode, short_reason(result.stderr)) if observed == 'unavailable'
        else display_name(label or short_reason(result.stdout) or 'empty')[:80], output))
    return ([dict(event='observe', id=tid, observation=observation)] if previous != observed else []), 1


def poll_cloud_tasks(root, tasks, stamp, quiet=False, notes=None):
    rows, code = [], 0
    for task in tasks:
        found, status = cloud_status_rows(root, task, quiet, notes)
        rows += found
        code = max(code, status)
    append_checked(root, rows, stamp)
    return code


# --- pasted runs: the user pastes the prompt into Codex web by hand (codex_cloud_batch collects them) ---------------

PASTED_OPTIONS_REFUSAL = ('assign --pasted takes no --{}: it records a Codex Cloud run the user started by hand; '
                          'nothing is submitted')


def pasted_refusal(tid, previous):
    """Why tid cannot be recorded as pasted, or None: only a recorded, queued codex-cloud task moves to running (a
    mistyped id must not become a phantom running task). Checked before and again under the ledger lock."""
    if not previous:
        return ('{0} is not recorded; queue it first (xq.py assign --id {0} --executor codex-cloud --brief <b> records '
                'it as queued), then record the paste'.format(tid))
    if previous.get('executor') != CODEX_CLOUD or previous.get('status') != 'queued':
        return ('{0} is {1} (executor {2}); --pasted records a queued codex-cloud task the user handed to Codex Cloud '
                'by hand'.format(tid, previous.get('status'), previous.get('executor') or '-'))
    return None


def prepare_pasted_assign(root, a):
    """assign --pasted --branch: the queued codex-cloud task the user handed to Codex Cloud by hand."""
    for option in ('worktree', 'job', 'prompt', 'follows'):
        if getattr(a, option, None):
            fail(PASTED_OPTIONS_REFUSAL.format(option))
    if getattr(a, 'read_only', False):
        fail(PASTED_OPTIONS_REFUSAL.format('read-only'))
    valid_branch(a.branch, root)
    if not a.branch.startswith(PASTED_BRANCH_PREFIX) or a.branch == PASTED_BRANCH_PREFIX:
        fail('--branch must name the {}... branch the pasted run pushes (e.g. {}cloud-batch-NN)'.format(
            PASTED_BRANCH_PREFIX, PASTED_BRANCH_PREFIX))
    previous = ledger.state(root).get(a.id)
    refusal = pasted_refusal(a.id, previous)
    if refusal:
        fail(refusal)
    if a.brief is None:
        a.brief = previous.get('brief')
        a.note = previous.get('note') if a.note is None else a.note
    if a.brief is None:
        fail('{} was queued without a brief; pass --brief'.format(a.id))
    return dict(pasted=True, pasted_at=ledger.now(), branch=a.branch)


def pasted_hint(task):
    return '{}: pasted Codex Cloud run on {} (nothing to poll); collect it with xq.py cloud-collect --branch {}'.format(
        task['id'], display_name(str(task.get('branch'))), shlex.quote(str(task.get('branch'))))


def stall_message(branch, group, limit):
    claimed = next((t for t in group if t.get('cloud_claim')), None)
    names = ', '.join(t['id'] for t in group[:8])
    if claimed:
        when = 'claim {} (run {}) at {}, no Cloud-Done'.format(short(claimed['cloud_claim']),
                                                              claimed.get('cloud_run_id') or '-',
                                                              claimed.get('cloud_claim_at'))
    else:
        when = 'pasted at {}, no claim commit or Cloud-Done collected'.format(min(t['pasted_at'] for t in group))
    return ('codex-cloud {} stalled: {} after {:g} h (tasks {}); check the run in Codex web, then xq.py cloud-collect '
            '--branch {} or record finish --status failed yourself (reported once)'.format(
                display_name(branch), when, limit / 3600, names, shlex.quote(branch)))


def stall_started(group):
    """When the stall clock started: the recorded claim commit time, else the earliest paste."""
    claims = [t['cloud_claim_at'] for t in group if t.get('cloud_claim_at')]
    return claims[0] if claims else min((t.get('pasted_at') or '' for t in group), default='')


def report_stall_once(root, branch, group):
    """True the first time this run (branch and earliest paste) is reported, whether or not a claim was collected
    since; a private stamp keeps later hooks quiet. A stamp that cannot be written warns and reports again (loud)."""
    key = branch + '\0' + min((t.get('pasted_at') or '' for t in group), default='')
    name = 'stall-' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:16] + '.reported'
    path = root / CLOUD_REVIEW_DIR / name
    paths.safe_path(path)
    if path.exists():
        return False
    try:
        write_cloud_file(root, name, ledger.now() + '\n')
    except (OSError, SystemExit) as exc:
        print('WARN cannot write {}: {}'.format(CLOUD_REVIEW_DIR + '/' + name, exc), file=sys.stderr)
    return True


def pasted_stall_problems(root, tasks, settings):
    """Hook: a pasted run with no Cloud-Done after codex_cloud.stall_after is reported once per run;
    nothing is ever recorded as failed. Pasted tasks are exempt from the generic stale-running check."""
    pasted = [t for t in tasks if t.get('executor') == CODEX_CLOUD and t.get('status') == 'running' and
              t.get('pasted')]
    if not pasted or CODEX_CLOUD in settings.get('paused', []):
        return [], {t['id'] for t in pasted}
    limit = stall_seconds(settings)
    groups = {}
    for task in pasted:
        groups.setdefault(str(task.get('branch')), []).append(task)
    problems = []
    for branch, group in sorted(groups.items()):
        age = age_seconds(stall_started(group))
        acked = all(t.get('ack_until') and (age_seconds(t['ack_until']) or 0) < 0 for t in group)
        if age is not None and age > limit and not acked and report_stall_once(root, branch, group):
            problems.append(stall_message(branch, group, limit))
    return problems, {t['id'] for t in pasted}


def codex_cloud_doctor_checks(root, a, check, settings):
    """doctor --need codex-cloud: the Codex CLI, codex_cloud.env, origin, the cloud branch, and (online) the env."""
    codex = shutil.which('codex')
    check('Codex CLI', codex, codex or 'not on PATH', 'npm install -g @openai/codex; codex login')
    cloud = settings.get('codex_cloud', {})
    env = cloud.get('env')
    refusal = cloud_env_refusal(env)
    check('codex_cloud.env', env and not refusal, refusal or env or 'unset', CODEX_CLOUD_ENV_FIX)
    has_origin = runner.run(['git', 'remote', 'get-url', 'origin'], cwd=root).returncode == 0
    check('origin', has_origin, 'configured' if has_origin else 'not configured',
          'Codex Cloud runs on the pushed GitHub repository')
    branch = cloud.get('branch') or settings.get('main')
    print('codex-cloud branch: {}'.format(branch or 'default branch (config main / origin/HEAD)'))
    if a.offline or not (codex and env) or refusal:
        print('SKIP Codex Cloud environment probe ({})'.format(
            '--offline' if a.offline else 'needs codex and a valid environment id or name'))
        return
    probe = runner.run(['codex', 'cloud', 'list', '--env', env, '--limit', '1', '--json'], cwd=str(root), timeout=60,
                       stdin_null=True)
    if 'no cloud environments are available for this workspace' in (probe.stdout + '\n' + probe.stderr).lower():
        check('Codex Cloud workspace environments', False, 'no cloud environments are available for this workspace',
              CODEX_CLOUD_WORKSPACE_FIX)
        return
    check('Codex Cloud environment', probe.returncode == 0, 'reachable' if probe.returncode == 0 else
          short_reason(probe.stderr or probe.stdout) or 'exit {}'.format(probe.returncode),
          'codex login; check the environment id or name with codex cloud list')


def cloud_verify_delivery(root, t, a, checkout, next_verify):
    if t.get('pasted'):
        return t.get('head'), False  # Collected from the pushed branch, as for cloud tasks.
    if not a.force and t.get('status') == 'done' and not a.head and not t.get('head'):
        fail('a codex-cloud pass needs --head: apply the collected diff (xq.py codex-cloud-apply --id {}), review '
             'and commit it in that worktree, then {}'.format(t['id'], next_verify))
    return t.get('head'), not t.get('head')


def cloud_check_verified_head(root, t, a, head, checkout, next_verify):
    if a.force or t.get('status') != 'done' or t.get('pasted'):
        return
    if not t.get('cloud_diff_sha256') or t.get('cloud_diff_problems'):
        fail('{0} has no clean collected diff; run xq.py codex-cloud-collect --id {0} and inspect it before a '
             'pass'.format(t['id']))
    if t.get('cloud_applied_sha256') != t['cloud_diff_sha256'] or not t.get('worktree'):
        fail('{0}: the collected diff (sha256 {1}) is not the one xq.py codex-cloud-apply --id {0} applied; apply '
             'it, review and commit it in that worktree, then verify'.format(t['id'], t['cloud_diff_sha256'][:12]))
    if t.get('base'):
        check_beyond_base(root, t, head, checkout, next_verify)


class CodexCloudAdapter(ExecutorAdapter):
    """Codex Cloud tasks: submitted by assign from a pushed brief, polled with codex cloud status, delivered as a
    diff the lead collects, applies in a worktree at the recorded base, commits and verifies."""
    name = CODEX_CLOUD
    submits = True
    pastes = True
    pasted_branch_prefix = PASTED_BRANCH_PREFIX
    verify_needs_head = True
    observes_running_only = True
    delivery_label = 'recorded Codex Cloud'
    queued_hint = 'submit it: assign --id {0} --executor codex-cloud --brief <b> --submit (runs codex cloud exec)'
    heartbeat_fields = ('cloud_status',)
    prepare_assign = staticmethod(prepare_cloud_assign)
    submit = staticmethod(submit_cloud_task)
    verify_delivery = staticmethod(cloud_verify_delivery)
    check_verified_head = staticmethod(cloud_check_verified_head)
    doctor_checks = staticmethod(codex_cloud_doctor_checks)
    prepare_paste = staticmethod(prepare_pasted_assign)
    collect_pasted = staticmethod(collect_pasted_branch)
    hook_problems = staticmethod(pasted_stall_problems)
    # The applied worktree is inspected like a Codex worktree (uncommitted, untracked, ignored and index-hidden).
    local_sensitive = staticmethod(CodexAdapter.local_sensitive)

    @staticmethod
    def scope_paths(root, task, head):
        # A pasted batch shares one branch: as for cloud tasks, no declared-Files check over sibling commits.
        return None if task.get('pasted') else CodexAdapter.scope_paths(root, task, head)

    @staticmethod
    def reviewed_hits(root, task, tid, head, hits):
        if not task.get('pasted'):
            return hits
        exempt = pasted_reviewed_statuses(root, task, tid, head)
        return [path for path in hits if path not in exempt]

    @staticmethod
    def split_status_commits(root, extra):
        pasted = {tid: task for tid, task in ledger.state(root).items()
                  if task.get('executor') == CODEX_CLOUD and task.get('pasted')}
        if not extra or not pasted:
            return extra, []
        ids, branches = set(pasted), {task['branch'] for task in pasted.values() if task.get('branch')}
        kept, status_commits = [], []
        for parent, commits in extra:
            reviewed = [c for c in commits if not pasted_status_only(root, c[0], ids, branches)]
            status_commits += [c for c in commits if c not in reviewed]
            if reviewed:
                kept.append((parent, reviewed))
        return kept, status_commits

    @staticmethod
    def assign_event_fields(root, a):
        return dict(getattr(a, 'prepared', None) or {})

    @staticmethod
    def check_assign_artifacts(root, a, previous):
        if getattr(a, 'pasted', False):  # Again under the ledger lock: the task may have changed since prepare.
            refusal = pasted_refusal(a.id, previous)
            if refusal:
                fail(refusal)
        refuse_resubmission(root, a.id)
        if not a.queued and not getattr(a, 'pasted', False):  # A pasted run already happened: record it.
            check_cloud_slot(root, a)
        return False

    @staticmethod
    def poll(root, task, stamp, *, quiet=False, notes=None):
        if task.get('pasted'):
            if not quiet:
                print(pasted_hint(task))
            return 0
        if task.get('status') != 'running':
            if not quiet:
                print('{}: {} (nothing to poll)'.format(task['id'], task.get('status')))
            return 0
        return poll_cloud_tasks(root, [task], stamp, quiet, notes)

    @staticmethod
    def poll_all(root, explicit):
        known, stamp = snapshot(root)
        running = [t for t in known.values() if t.get('executor') == CODEX_CLOUD and t.get('status') == 'running']
        for task in running:
            if task.get('pasted'):
                print(pasted_hint(task))
        return poll_cloud_tasks(root, [t for t in running if not t.get('pasted')], stamp)

    @staticmethod
    def check_wait(tid, task):
        if task.get('pasted'):
            fail('{} is a pasted run; nothing to wait for: xq.py cloud-collect --branch {}'.format(
                tid, shlex.quote(str(task.get('branch')))))
        if task.get('status') == 'queued':
            fail('{0} is queued (not submitted); nothing to wait for. Submit: assign --id {0} --executor codex-cloud '
                 '--brief <b> --submit'.format(tid))

    @staticmethod
    def check_merge_head(root, task, head):
        if not task.get('head') or resolve_commit(root, head) != resolve_commit(root, task['head']):
            fail('verified head must match the recorded Codex Cloud delivery head; verify it again or use merge '
                 '--force for explicit reconciliation')
