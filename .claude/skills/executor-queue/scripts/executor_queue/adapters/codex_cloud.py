"""The Codex Cloud adapter (ADAPTERS): tasks submitted with `codex exec --cloud` from a pushed brief and refreshed by
asking their thread (codex_cloud_session), collected as the diff of the branch they push (codex_cloud_diff) and
verified like any delivery.

Unlike the other executors, xq submits this one itself (assign), because the thread id exists only in the output of
the submitting command: the assign event is the receipt written before the remote call, and the call's raw output
is saved next to the ledger.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

from ..core import ledger, paths
from ..core.brief import compose_out_refusal, compose_prompt, lint_brief_shape, read_brief_text
from ..core.config import brief_lint_settings, config
from ..core.ledger import snapshot
from ..core.repo import brief_path, origin_default, require_main, resolve_commit
from ..core.state import valid_branch
from ..core.util import display_name, fail, short, short_reason, SLOT_LIMITS
from ..port import runner
from ..port.adapter import ExecutorAdapter
from .cloud import pushed_brief_base
from .codex import check_beyond_base, CodexAdapter
from .codex_cloud_batch import (age_seconds, CODEX_CLOUD, collect_pasted_branch, PASTED_BRANCH_PREFIX,
                                pasted_reviewed_statuses, pasted_status_only, stall_seconds)
from .codex_cloud_session import (CLOUD_REVIEW_DIR, delivery_branch, delivery_section, poll_cloud_tasks,
                                  submit_cloud_task, write_cloud_file)


# One argv string: Linux refuses a single argument above 128 KiB (MAX_ARG_STRLEN).
CODEX_CLOUD_QUERY_MAX = 100000
CODEX_CLOUD_MIN_VERSION = (0, 175)  # `codex exec --cloud` replaced `codex cloud` and `codex apply`
CODEX_CLOUD_UPDATE = 'update the Codex CLI: npm install -g @openai/codex'
CLOUD_OPTIONS_REFUSAL = ('assign --executor codex-cloud takes no --{}: xq composes the prompt, submits it with codex '
                         'exec --cloud and records the thread id; codex-cloud-apply creates the worktree later')
CODEX_CLOUD_ENV_FIX = ('remove codex_cloud.env (the environment is then inferred from origin) or set it to an id with '
                       'asenvcfg_ from Codex web; see references/codex-cloud-setup.md')
ENV_ID_RE = re.compile(r'[A-Za-z0-9_.-]*asenvcfg_[A-Za-z0-9_.-]+')


def cloud_env_refusal(env):
    """Diagnose common copy/paste mistakes without contacting the CLI."""
    if env and (env.startswith('ccarenv_') or '://' in env):
        return 'instance id or URL, not an environment id or name'
    return None


def cloud_env_warning(env):
    """Why a configured codex_cloud.env is not passed to codex exec --cloud, or None (codex accepts only an id)."""
    if not env or ENV_ID_RE.fullmatch(env):
        return None
    return ('codex_cloud.env {} is not an environment id (codex exec --cloud takes only an id with asenvcfg_, not a '
            'name): not passed, the environment is inferred from origin; {}'.format(
                json.dumps(env), CODEX_CLOUD_ENV_FIX))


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


def submission_env(settings):
    """The environment id to pass, or None (inferred from origin); warns about a value that is not an id."""
    warning = cloud_env_warning(settings.get('env'))
    if warning:
        print('WARN ' + warning, file=sys.stderr)
    return None if warning else settings.get('env')


def submission_branch(root, settings):
    """The branch the brief is checked on; it must be origin's default branch, the only one Codex Cloud starts
    from."""
    if settings.get('attempts', 1) > 1:
        fail('codex_cloud.attempts is {}, but codex exec --cloud runs one attempt (best-of-N is gone); remove it or '
             'set it to 1, and submit further attempts under fresh ids'.format(settings['attempts']))
    branch = settings.get('branch') or require_main(root)
    head = runner.git('ls-remote', '--symref', 'origin', 'HEAD', check=False, cwd=root)
    match = re.search(r'^ref: refs/heads/(\S+)\tHEAD$', head, re.M)
    default = match.group(1) if match else origin_default(root)
    if branch != default:
        fail('codex-cloud branch {} is not the origin default branch ({}): codex exec --cloud has no --branch and '
             'always starts from the default branch; push the brief there and set codex_cloud.branch (or main) to '
             'it'.format(display_name(branch), display_name(default or 'unknown')))
    return branch


def refuse_used_delivery_branch(root, tid):
    """A delivery branch that already exists on origin could be mistaken for this task's work."""
    branch = delivery_branch(tid)
    valid_branch(branch, root)
    if runner.git('ls-remote', '--heads', 'origin', 'refs/heads/' + branch, cwd=root).strip():
        fail('origin already has the delivery branch {}; assign a fresh id'.format(branch))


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
    settings = config(root).get('codex_cloud', {})
    refuse_resubmission(root, a.id)
    if a.queued:
        return {}
    branch = submission_branch(root, settings)
    env = submission_env(settings)
    path, brief = brief_path(root, a.brief)
    lint_cloud_brief(root, path)
    base = pushed_brief_base(root, path, brief, branch)
    refuse_used_delivery_branch(root, a.id)
    text = compose_prompt(root, read_brief_text(path), brief, config(root).get('context_files', []))
    text += delivery_section(a.id, base, branch)
    size = len(text.encode('utf-8'))
    if size > CODEX_CLOUD_QUERY_MAX:
        fail('composed prompt is {} bytes (max {} for one codex exec argument); trim context_files or the '
             'brief'.format(size, CODEX_CLOUD_QUERY_MAX))
    prompt, digest = write_cloud_file(root, a.id + '.prompt.md', text)
    return dict(base=base, branch=branch, env=env, prompt=str(root / prompt), prompt_sha256=digest)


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


def codex_cloud_cli_checks(root, check):
    """The installed codex is new enough and its exec command has --cloud (local --version and --help only)."""
    shown = runner.run(['codex', '--version'], cwd=str(root), stdin_null=True)
    match = re.search(r'\b(\d+)\.(\d+)(?:\.\d+)?', shown.stdout) if shown.returncode == 0 else None
    check('Codex CLI version', match and tuple(map(int, match.groups())) >= CODEX_CLOUD_MIN_VERSION,
          match.group(0) if match else short_reason(shown.stderr or shown.stdout) or 'unknown',
          'needs >= 0.175; ' + CODEX_CLOUD_UPDATE)
    usage = runner.run(['codex', 'exec', '--help'], cwd=str(root), stdin_null=True)
    listed = usage.returncode == 0 and re.search(r'(?<![\w-])--cloud(?![\w-])', usage.stdout)
    check('codex exec --cloud', listed, 'available' if listed else 'not listed by codex exec --help',
          CODEX_CLOUD_UPDATE)


def codex_cloud_doctor_checks(root, a, check, settings):
    """doctor --need codex-cloud: the Codex CLI and its cloud support, codex_cloud.env, origin and the cloud branch.
    Local checks only: nothing here can see the environment itself (a cloud run would use the owner's quota)."""
    codex = shutil.which('codex')
    check('Codex CLI', codex, codex or 'not on PATH', 'npm install -g @openai/codex; codex login')
    if codex:
        codex_cloud_cli_checks(root, check)
    cloud = settings.get('codex_cloud', {})
    env = cloud.get('env')
    refusal, warning = cloud_env_refusal(env), cloud_env_warning(env)
    if warning and not refusal:
        print('WARN ' + warning)
    else:
        check('codex_cloud.env', not refusal, refusal or env or 'unset (inferred from origin)', CODEX_CLOUD_ENV_FIX)
    if cloud.get('attempts', 1) > 1:
        check('codex_cloud.attempts', False, str(cloud['attempts']), 'codex exec --cloud runs one attempt; set it to 1')
    has_origin = runner.run(['git', 'remote', 'get-url', 'origin'], cwd=root).returncode == 0
    check('origin', has_origin, 'configured' if has_origin else 'not configured',
          'Codex Cloud runs on the pushed GitHub repository')
    branch = cloud.get('branch') or settings.get('main')
    print('codex-cloud branch: {}'.format(branch or 'default branch (config main / origin/HEAD)'))
    print('NOTE the Codex Cloud environment itself is not probed; check it with a smoke task in Codex web '
          '(references/codex-cloud-setup.md)')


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
    """Codex Cloud tasks: submitted by assign from a pushed brief, polled by asking their thread, delivered as a
    pushed branch whose diff the lead collects, applies in a worktree at the recorded base, commits and verifies."""
    name = CODEX_CLOUD
    submits = True
    pastes = True
    pasted_branch_prefix = PASTED_BRANCH_PREFIX
    verify_needs_head = True
    observes_running_only = True
    delivery_label = 'recorded Codex Cloud'
    queued_hint = 'submit it: assign --id {0} --executor codex-cloud --brief <b> --submit (runs codex exec --cloud)'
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
