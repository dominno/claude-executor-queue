"""Pasted Codex Cloud batches (ADAPTERS): the user pastes a batch prompt into Codex web by hand, the run pushes one
branch (codex/cloud-batch-NN) and `cloud-collect --branch` imports its codex-cloud tasks.

Claim protocol: the run first pushes a claim commit whose trailers are `Cloud-Run: <branch>`, `Cloud-Run-Id: <id>` and
`Cloud-Base: <sha>`, then per task an implementation commit naming the task id and a status file
.agents/cloud-status/<id>.json (the cloud report fields plus an optional blocker), a batch file
.agents/cloud-status/batch-NN.json, and last a commit with the trailer `Cloud-Done: <branch>`. Nothing is collected
before Cloud-Done, and then every pasted task needs its status file (a missing one is MISSING, never a delivery). A
run without a claim commit (started before the protocol) is collected from status files when present, otherwise from
the newest commit whose subject starts with the task id; a task with neither stays running.
Only status files the branch changes (base..branch) count, so reports merged from earlier batches are never read.
"""

import datetime
import json
import re

from ..core import ledger, repo
from ..core.config import config
from ..core.ledger import append_checked, executor_observation, snapshot
from ..core.repo import ancestor, require_main
from ..core.state import parse_timestamp
from ..core.util import display_name, duration_seconds, fail, ID_RE, short, STATUS_DIR
from ..port import runner
from .cloud_collect import cloud_status_entries
from .cloud_report import (clean_report, cloud_commit, cloud_report_history, cloud_report_history_errors,
                           cloud_report_shape_errors, report_hash, REPORT_MAX_BYTES, REPORT_MAX_TEXT)


CODEX_CLOUD = 'codex-cloud'
PASTED_BRANCH_PREFIX = 'codex/'
DEFAULT_STALL = '4h'
BATCH_FILE_RE = re.compile(r'^batch-[0-9]+$')
TRAILER_RE = re.compile(r'^(Cloud-Run|Cloud-Run-Id|Cloud-Base|Cloud-Done):[ \t]*(\S+)[ \t]*$')
NEXT_STEP = ('Next: inspect the untrusted branch before tests; verify each task (verify --id <id> --by <reader> ...), '
             'record independent verdicts; merge accepted tasks only with user authorization.')


# --- commits and trailers -----------------------------------------------------------------------------------------

def trailers(message):
    """Cloud-* trailers of a commit message: its last paragraph, after a subject (first value of each key)."""
    paragraphs = message.strip().replace('\r\n', '\n').split('\n\n')
    found = {}
    if len(paragraphs) < 2:
        return found
    for line in paragraphs[-1].splitlines():
        match = TRAILER_RE.match(line.strip())
        if match:
            found.setdefault(match.group(1), match.group(2))
    return found


def branch_commits(root, start, ref):
    """[(sha, commit time as unix seconds, message)] of start..ref, newest first."""
    output = runner.git('log', '-z', '--format=%H%x1f%ct%x1f%B', start + '..' + ref, cwd=root)
    rows = []
    for record in filter(None, output.split('\0')):
        sha, stamp, message = record.lstrip('\n').split('\x1f', 2)
        rows.append((sha, int(stamp), message))
    return rows


def commit_paths(root, commit):
    output = runner.git('diff-tree', '--no-commit-id', '--name-only', '-r', '-m', '--root', '-z', commit, cwd=root)
    return [path for path in output.split('\0') if path]


def utc_text(stamp):
    return datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def main_ref(root, main):
    for ref in ('refs/heads/' + main, 'refs/remotes/origin/' + main):
        if runner.run(['git', 'rev-parse', '--verify', '-q', ref + '^{commit}'], cwd=root).returncode == 0:
            return ref
    fail('default branch {} is not available locally; fetch it or pass --main'.format(display_name(main)))


def read_run(root, branch, ref, main):
    """The batch facts from the commits the branch adds to main: base, claim, run id and Cloud-Done."""
    fork = runner.git('merge-base', ref, main_ref(root, main), check=False, cwd=root).strip()
    if not fork:
        fail('{} shares no history with {}; nothing collected'.format(display_name(branch), display_name(main)))
    run = dict(base=fork, claim=None, claim_at=None, run_id=None, done=None, problems=[], warnings=[])
    commits = branch_commits(root, fork, ref)
    claims = [(sha, stamp, trailers(message)) for sha, stamp, message in commits
              if trailers(message).get('Cloud-Run') == branch]
    dones = [sha for sha, _, message in commits if trailers(message).get('Cloud-Done') == branch]
    if claims:
        sha, stamp, found = claims[0]
        if len(claims) > 1:
            run['warnings'].append('WARN {}: {} claim commits; using the newest, {}'.format(
                display_name(branch), len(claims), short(sha)))
        base = cloud_commit(root, found.get('Cloud-Base'))
        if not base or not ancestor(base, sha, root):
            run['problems'].append('PROBLEM {}: claim {} names Cloud-Base {}, not a commit the claim descends '
                                   'from'.format(display_name(branch), short(sha),
                                                 display_name(found.get('Cloud-Base') or '-')[:64]))
        else:
            run['base'] = base
        run.update(claim=sha, claim_at=utc_text(stamp),
                   run_id=display_name(found['Cloud-Run-Id'])[:120] if found.get('Cloud-Run-Id') else None)
        dones = [done for done in dones if ancestor(sha, done, root)]
    run['done'] = dones[0] if dones else None
    run['commits'] = commits
    return run


def changed_status_entries(root, base, ref):
    """{path: (mode, type, blob)} of the status files base..ref adds or changes (deleted ones are gone)."""
    names = runner.git('diff', '--name-only', '-z', '--no-renames', base, ref, '--', STATUS_DIR, cwd=root).split('\0')
    entries = cloud_status_entries(root, ref)
    return {name: entries[name] for name in names if name in entries}


def status_stem(path):
    prefix = STATUS_DIR + '/'
    if not path.startswith(prefix) or not path.endswith('.json') or '/' in path[len(prefix):]:
        return None
    return path[len(prefix):-len('.json')]


def small_json(root, mode, kind, blob):
    """The parsed JSON of a regular status blob within REPORT_MAX_BYTES, else None."""
    if kind != 'blob' or mode not in ('100644', '100755'):
        return None
    if int(runner.git('cat-file', '-s', blob, cwd=root).strip()) > REPORT_MAX_BYTES:
        return None
    try:
        return json.loads(runner.git('cat-file', 'blob', blob, cwd=root))
    except (ValueError, RecursionError):
        return None


def stall_seconds(settings):
    return duration_seconds(settings.get('codex_cloud', {}).get('stall_after', DEFAULT_STALL))


def age_seconds(value):
    """Seconds since a zoned ISO timestamp, or None."""
    try:
        return (datetime.datetime.now(datetime.timezone.utc) - parse_timestamp(value)).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None


# --- collection ---------------------------------------------------------------------------------------------------

class PastedCollection:
    """What one cloud-collect reads from a fetched pasted branch (no ledger lock held): rows, problems, lines."""

    def __init__(self, root, tasks, branch, ref, main, run):
        self.root, self.tasks, self.branch, self.ref, self.main, self.run = root, tasks, branch, ref, main, run
        self.pasted = {tid: t for tid, t in tasks.items() if t.get('executor') == CODEX_CLOUD and t.get('pasted') and
                       t.get('branch') == branch and not t.get('closed') and not t.get('imported')}
        self.rows, self.problems, self.lines, self.reported = [], [], [], set()
        self.batch_sha256 = None

    def collect(self):
        entries = changed_status_entries(self.root, self.run['base'], self.ref)
        if self.run['claim'] and not self.run['done']:
            return self.waiting(entries)
        batch = {name: entry for name, entry in entries.items()
                 if status_stem(name) not in self.pasted and BATCH_FILE_RE.fullmatch(status_stem(name) or '')}
        for name, entry in sorted(batch.items()):
            self.batch_file(name, entry)
        for name, entry in sorted(entries.items()):
            if name not in batch:
                self.status_entry(name, entry)
        for tid, task in sorted(self.pasted.items()):
            if task.get('status') == 'running' and tid not in self.reported:
                self.prefix_entry(tid)
        self.check_distinct_heads()

    def run_fields(self):
        fields = dict(cloud_claim=self.run['claim'], cloud_claim_at=self.run['claim_at'],
                      cloud_run_id=self.run['run_id'], cloud_done=self.run['done'],
                      cloud_batch_sha256=self.batch_sha256)
        return {key: value for key, value in fields.items() if value}

    def waiting(self, entries):
        """Claimed, no Cloud-Done: record the claim on the running tasks, collect nothing."""
        run = self.run
        self.lines.append('WAITING {}: claim {} (run {}) at {}; no Cloud-Done yet, nothing collected ({} status '
                          'file(s) so far)'.format(display_name(self.branch), short(run['claim']), run['run_id'] or '-',
                                                   run['claim_at'], len(entries)))
        limit = stall_seconds(config(self.root))
        age = age_seconds(run['claim_at'])
        if limit and age is not None and age > limit:
            self.lines.append('STALLED {}: no Cloud-Done {:.1f} h after the claim; check the run in Codex web '
                              '(nothing is recorded as failed)'.format(display_name(self.branch), age / 3600))
        for tid, task in sorted(self.pasted.items()):
            if task.get('status') == 'running' and task.get('cloud_claim') != run['claim']:
                self.rows.append(dict(event='seen', id=tid, observation=executor_observation(CODEX_CLOUD, 'running'),
                                      **self.run_fields()))

    def batch_file(self, name, entry):
        data = small_json(self.root, *entry)
        if data is None:
            self.lines.append('WARN {}: batch file is not a regular JSON file within {} bytes; ignored'.format(
                display_name(name), REPORT_MAX_BYTES))
            return
        self.batch_sha256 = report_hash(data)
        self.lines.append('batch file {} (sha256 {})'.format(display_name(name), self.batch_sha256[:12]))

    def owned(self, stem, name):
        """The pasted task a status file belongs to, or None after recording why it is not collected."""
        if stem is None or not ID_RE.fullmatch(stem):
            self.problems.append('PROBLEM {}: invalid status path'.format(display_name(name)))
            return None
        if stem in self.pasted:
            return self.pasted[stem]
        other = self.tasks.get(stem) or {}
        if other.get('executor') == CODEX_CLOUD and other.get('status') == 'queued' and not other.get('closed'):
            self.problems.append('PROBLEM {0}: status file on {1} but {0} is queued; record the paste first: xq.py '
                                 'assign --id {0} --executor codex-cloud --pasted --branch {1}'.format(
                                     stem, display_name(self.branch)))
        elif other.get('executor') == CODEX_CLOUD and other.get('pasted') and not other.get('closed'):
            self.problems.append('PROBLEM {}: status file on {} but the task was pasted on {}'.format(
                stem, display_name(self.branch), display_name(str(other.get('branch')))))
        else:
            self.lines.append('SKIP foreign {}: no pasted codex-cloud task on this branch'.format(stem))
        return None

    def status_entry(self, name, entry):
        stem = status_stem(name)
        task = self.owned(stem, name)
        if task is None:
            return
        self.reported.add(stem)
        data = small_json(self.root, *entry)
        if data is None:
            self.problems.append('PROBLEM {}: status file must be a regular JSON file within {} bytes'.format(
                stem, REPORT_MAX_BYTES))
        elif task.get('status') != 'running':
            if task.get('report_sha256') and task['report_sha256'] != report_hash(data):
                self.problems.append('CHANGED {}: the status file differs from the collected report; reconcile '
                                     'explicitly'.format(stem))
            elif task.get('cloud_collected') == 'commit-prefix':
                reported = data.get('status') if isinstance(data, dict) else None
                self.lines.append('CHANGED {}: a status file (status {}) appeared after the task was collected as {} '
                                  'from its task-id commit (commit-prefix); nothing recorded, review it before '
                                  'verifying'.format(stem, display_name(str(reported))[:40], task.get('status')))
            else:
                self.lines.append('SKIP {}: already collected ({})'.format(stem, task.get('status')))
        else:
            self.accept(stem, task, data)

    def report_errors(self, tid, task, data):
        base = self.run['base']
        reasons = cloud_report_shape_errors(data, tid, base)
        if isinstance(data, dict):
            history = cloud_report_history(self.root, data, dict(task, base=base, main=self.main), self.ref)
            reasons += cloud_report_history_errors(data, tid, base, self.branch, history)
            blocker = data.get('blocker')
            if blocker is not None and not (isinstance(blocker, str) and len(blocker) <= REPORT_MAX_TEXT):
                reasons.append('blocker must be a string (max {}) or null'.format(REPORT_MAX_TEXT))
        return reasons

    def accept(self, tid, task, data):
        reasons = self.report_errors(tid, task, data)
        if reasons:
            self.problems.append('PROBLEM {}: {}'.format(tid, '; '.join(reasons)))
            return
        report = clean_report(data)
        if isinstance(data.get('blocker'), str):
            report['blocker'] = data['blocker']
        try:
            json.dumps(report, ensure_ascii=False).encode('utf-8')
        except UnicodeEncodeError:
            self.problems.append('PROBLEM {}: report fields contain invalid Unicode'.format(tid))
            return
        self.finish(tid, report['status'], report['summary'], cloud_commit(self.root, report['head']),
                    report['tests'], 'status-file', report=report, report_sha256=report_hash(data))

    def finish(self, tid, status, summary, head, tests, how, **extra):
        self.rows.append(dict(event='finish', id=tid, status=status, summary=summary[:2000], head=head, tests=tests,
                              branch=self.branch, base=self.run['base'], cloud_collected=how,
                              observation=executor_observation(CODEX_CLOUD, status), **self.run_fields(), **extra))
        self.lines.append('COLLECTED {}: {} (head {}, {})'.format(tid, status, short(head), how))

    def prefix_commit(self, tid):
        """(sha, subject) of the newest commit whose subject starts with the task id and that changes more than
        status files, or None."""
        pattern = re.compile(r'^\[?' + re.escape(tid) + r'(?![A-Za-z0-9._-])')
        for sha, _, message in self.run['commits']:
            subject = message.strip().split('\n', 1)[0]
            if not pattern.match(subject) or not ancestor(self.run['base'], sha, self.root):
                continue
            paths = commit_paths(self.root, sha)
            if paths and not all(status_stem(path) is not None for path in paths):
                return sha, subject
        return None

    def prefix_entry(self, tid):
        if self.run['claim']:  # Claimed and Cloud-Done: the run had to report every task.
            self.problems.append('MISSING {}: no status file on {}; a claimed run reports every task (the task-id '
                                 'commit fallback is only for runs without a claim commit)'.format(
                                     tid, display_name(self.branch)))
            return
        found = self.prefix_commit(tid)
        if found:
            sha, subject = found
            summary = 'collected from task-id commit {} on {} (no status file): {}'.format(
                short(sha), self.branch, display_name(subject)[:300])
            self.finish(tid, 'done', summary, sha, [], 'commit-prefix')
        elif self.run['done']:
            self.problems.append('MISSING {}: no status file and no commit starting with {} on {}'.format(
                tid, tid, display_name(self.branch)))
        else:
            self.lines.append('PENDING {}: no status file or task-id commit on {} yet; still running'.format(
                tid, display_name(self.branch)))

    def check_distinct_heads(self):
        owners = {}
        for row in self.rows:
            if row.get('event') == 'finish' and row['status'] == 'done':
                peer = owners.setdefault(row['head'], row['id'])
                if peer != row['id']:
                    self.problems.append('PROBLEM {}: done head {} is also the head of {}'.format(
                        row['id'], short(row['head']), peer))


def collect_pasted_branch(root, a):
    """cloud-collect --branch codex/...: fetch the pasted run and import its tasks (atomic: any PROBLEM records
    nothing)."""
    if a.discover or a.batch:
        fail('a pasted codex-cloud branch is collected with --branch alone; drop --discover and --batch')
    tasks, stamp = snapshot(root)
    main = require_main(root, a.main)
    ref = repo.fetch_branch(a.branch, root)
    run = read_run(root, a.branch, ref, main)
    collection = PastedCollection(root, tasks, a.branch, ref, main, run)
    if not run['problems']:
        collection.collect()
    problems = run['problems'] + collection.problems
    for line in run['warnings'] + collection.lines + problems:
        print(line)
    if not problems:
        append_checked(root, collection.rows, stamp)
    collected = sum(row['event'] == 'finish' for row in collection.rows) if not problems else 0
    running = sum(t.get('status') == 'running' for t in collection.pasted.values()) - collected
    print('codex-cloud {}: {}; collected {}, running {}{}'.format(
        display_name(a.branch), 'claim {} (run {}), Cloud-Done {}'.format(
            short(run['claim']), run['run_id'] or '-', short(run['done'])) if run['claim'] else
        'no claim commit (collected from status files or task-id commits)', collected, running,
        '; nothing recorded' if problems else ''))
    print(NEXT_STEP)
    return 1 if problems else 0


# --- verify and merge ---------------------------------------------------------------------------------------------

def pasted_reviewed_statuses(root, task, tid, head):
    """Status paths at head that are this batch's data, not changes to review: sibling reports cloud-collect recorded
    (unchanged since) and batch files."""
    known = ledger.state(root)
    siblings = {sid: s for sid, s in known.items() if sid != tid and s.get('executor') == CODEX_CLOUD and
                s.get('pasted') and s.get('branch') == task.get('branch') and s.get('report_sha256')}
    exempt = set()
    for path, entry in cloud_status_entries(root, head).items():
        stem = status_stem(path)
        if stem is None or (stem not in siblings and (stem in known or not BATCH_FILE_RE.fullmatch(stem))):
            continue
        data = small_json(root, *entry)
        if data is not None and (stem not in siblings or report_hash(data) == siblings[stem]['report_sha256']):
            exempt.add(path)
    return exempt


def pasted_status_only(root, commit, ids, branches):
    """True for a commit that changes only status files of pasted tasks or batch files, or an empty commit whose
    Cloud-Done or Cloud-Run trailer names a pasted task's branch."""
    paths = commit_paths(root, commit)
    if not paths:
        found = trailers(runner.git('log', '-1', '--format=%B', commit, cwd=root))
        return found.get('Cloud-Done') in branches or found.get('Cloud-Run') in branches
    stems = [status_stem(path) for path in paths]
    return all(stem is not None and (stem in ids or BATCH_FILE_RE.fullmatch(stem)) for stem in stems)
