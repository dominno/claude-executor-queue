"""Codex Cloud threads (ADAPTERS): submit a recorded task with `codex exec --cloud --json`, and ask its thread for the
result with `codex exec resume --cloud --json`.

The local client only starts the remote turn: ending it does not stop the turn, so xq records the thread id the
moment it is printed and detaches once the work is under way. A thread that still works refuses a resume without
sending anything, which is how poll sees 'running'; an idle thread is asked (one short turn) to repeat its XQ-RESULT
line. A done report counts only when the delivery branch on origin has exactly the reported head."""

import hashlib
import os
from pathlib import Path
import shlex

from ..core import ledger, paths, repo
from ..core.ledger import append, append_checked, executor_observation
from ..core.util import fail, short, short_reason
from ..port import runner
from .codex_cloud_batch import CODEX_CLOUD
from .codex_cloud_parse import (active_turn, event_thread, exec_event, exec_events, final_text, parse_result,
                                started_threads, THREAD_ID_RE, turn_state)
from .private_output import process_record, raw_excerpt, write_private


CLOUD_REVIEW_DIR = '.agents/review/codex-cloud'  # private: init excludes .agents/review/
CODEX_CLOUD_EXEC_TIMEOUT = 150  # then detach; the remote turn goes on
CODEX_CLOUD_POLL_TIMEOUT = 300  # one short status turn, including waking the environment
DELIVERY_BRANCH_PREFIX = 'codex/xq-'
RESULT_LINE = 'XQ-RESULT: {"status":"done|failed|blocked","head":"<full 40-character sha or null>","summary":"..."}'
DELIVERY_SECTION = '''
----- BEGIN xq delivery {tid} -----
How to deliver task {tid}. This section is written by xq and applies on top of the brief above.
1. Start from commit {base}: check that it exists, then `git switch -c {branch} {base}`. If it does not exist, stop
   and report blocked.
2. Commit the finished work on that branch with the task id {tid} in the commit message.
3. Push only that branch: `git push origin HEAD:refs/heads/{branch}`. Never push {main} or any other branch, never
   force-push and never open a pull request. If the push is impossible, say so and report blocked.
4. End your final answer with exactly one line in this form, with the pushed commit as head (null when nothing was
   pushed):
{result}
----- END xq delivery {tid} -----
'''
STATUS_PROMPT = ('Status check for task {tid}. Do not change, commit or push anything. Reply with only the XQ-RESULT '
                 'line of your work on this task, in the form {result} If the work is unfinished, use status blocked '
                 'and say in summary what is missing.')
CHECK_WEB = 'check the task in Codex web (chatgpt.com/codex)'
FRESH_ID = ('Never submit {0} again: record finish --id {0} --status failed --summary "<what happened>", then assign '
            'a fresh id')


def write_cloud_file(root, name, text):
    """Write text or bytes to private .agents/review/codex-cloud/<name>; (repo-relative path, sha256)."""
    return write_private(root, CLOUD_REVIEW_DIR, name, text)


def delivery_branch(tid):
    return DELIVERY_BRANCH_PREFIX + tid


def delivery_section(tid, base, main):
    return DELIVERY_SECTION.format(tid=tid, base=base, branch=delivery_branch(tid), main=main, result=RESULT_LINE)


# --- submit -------------------------------------------------------------------------------------------------------

def exec_argv(fields, query):
    env = ['--env', fields['env']] if fields.get('env') else []
    return ['codex', 'exec', '--cloud', *env, '--json', '--', query]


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


class SubmissionWatch:
    """Follows the submit output line by line: records the thread id at once, and says when to detach."""

    def __init__(self, root, tid):
        self.root, self.tid, self.events, self.job = root, tid, [], None

    def __call__(self, line):
        event = exec_event(line)
        if event is None:
            return False
        self.events.append(event)
        if self.job is None and event_thread(event):
            self.job = event_thread(event)
            print('{}: Codex Cloud thread {}'.format(self.tid, self.job), flush=True)
            try:
                append(self.root, dict(event='seen', id=self.tid, job=self.job))
            except (OSError, SystemExit) as exc:  # The final receipt records it again; keep the output until then.
                print('WARN {}: cannot record the thread id yet: {}'.format(self.tid, exc), flush=True)
        return turn_state(self.events)[1]


def submit_cloud_task(root, a, dry_run=False):
    """Run codex exec --cloud for the recorded assignment (assign --submit) and record its receipt: submit_started
    before the call, the thread id as soon as it is printed, then the outcome. Without --submit the task stays
    queued."""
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
        print('base {} (origin {}), delivery branch {}, prompt sha256 {}; nothing recorded'.format(
            short(fields['base']), fields['branch'], delivery_branch(a.id), fields['prompt_sha256'][:12]))
        return 0
    query = recorded_query(ledger.state(root).get(a.id, {'id': a.id}))
    task = start_submission(root, a.id)
    result = runner.run_lines(exec_argv(task, query), SubmissionWatch(root, a.id), cwd=str(root),
                              timeout=CODEX_CLOUD_EXEC_TIMEOUT)
    output, digest = write_cloud_file(root, a.id + '.exec.txt', process_record(result))
    events = exec_events(result.stdout)
    threads, reason = started_threads(events), submission_problem(result, events)
    row = dict(event='seen', id=a.id, cloud_exec_exit=result.returncode, cloud_exec_ended=result.ended,
               cloud_exec_output=output, cloud_exec_sha256=digest,
               cloud_exec_excerpt=raw_excerpt(result.stdout or result.stderr),
               observation=executor_observation(CODEX_CLOUD, 'unknown' if reason else 'running'))
    if threads:
        row['job'] = threads[0]
    report = parse_result(final_text(events))[0] if not reason else None
    if report:
        row['cloud_result'] = report  # The task already answered: poll uses this without another turn.
    append(root, row)  # The receipt is never dropped, even if the task changed meanwhile.
    return report_submission(a.id, task, threads, reason, output)


def submission_problem(result, events):
    """Why the output does not show one thread with a started turn, or None."""
    threads = started_threads(events)
    started, _, failed = turn_state(events)
    if len(threads) > 1:
        return 'printed {} thread ids'.format(len(threads))
    if result.ended == 'exit' and result.returncode:
        return 'exited {}: {}'.format(result.returncode, short_reason(result.stderr or result.stdout))
    if not threads:
        return 'printed no thread id'
    if failed:
        return 'reported a failed turn'
    return None if started else 'showed no started turn'


def report_submission(tid, task, threads, reason, output):
    if not reason:
        print('{}: submitted as Codex Cloud thread {} (env {}, base {}, delivers {}); next: xq.py poll --id {} '
              '--wait'.format(tid, threads[0], task.get('env') or 'inferred from origin', short(task['base']),
                              delivery_branch(tid), tid))
        return 0
    if threads:
        print('PROBLEM {}: codex exec --cloud {} after starting thread {} (recorded; raw output {}); the task may '
              'still run: xq.py poll --id {} asks the thread, or {}'.format(tid, reason, threads[0], output, tid,
                                                                            CHECK_WEB))
        return 1
    print('PROBLEM {}: codex exec --cloud {} (raw output {}); a task may still exist: {}. {}'.format(
        tid, reason, output, CHECK_WEB, FRESH_ID.format(tid)))
    return 1


# --- poll ---------------------------------------------------------------------------------------------------------

def ask_thread(root, task):
    """(state, report, detail) from one status question: 'running' (an active turn; nothing was sent), 'answered'
    with a report, 'unavailable' (the call failed) or 'unknown'."""
    tid, job = task['id'], task['job']
    result = runner.run(['codex', 'exec', 'resume', '--cloud', '--json', job,
                         STATUS_PROMPT.format(tid=tid, result=RESULT_LINE)], cwd=str(root),
                        timeout=CODEX_CLOUD_POLL_TIMEOUT, stdin_null=True)
    output, _ = write_cloud_file(root, tid + '.poll.txt', process_record(result))
    if active_turn(result):
        return 'running', None, 'active turn'
    if result.returncode:
        return 'unavailable', None, 'exit {}: {}; raw output {}'.format(
            result.returncode, short_reason(result.stderr or result.stdout), output)
    events = exec_events(result.stdout)
    if any(thread != job for thread in started_threads(events)) or turn_state(events)[2]:
        return 'unknown', None, 'another thread or a failed turn answered; raw output {}'.format(output)
    report, reason = parse_result(final_text(events))
    return ('answered', report, None) if report else ('unknown', None, '{}; raw output {}'.format(reason, output))


def delivery_problem(root, tid, report):
    """(state, reason) while origin does not show the reported head on the delivery branch, else None."""
    branch = delivery_branch(tid)
    try:
        head = repo.fetch_branch(branch, root)
    except SystemExit:
        return 'unavailable', 'reported done, but origin branch {} could not be fetched (not pushed, or no ' \
                              'network)'.format(branch)
    if head != report['head']:
        return 'unknown', 'reported head {} but origin branch {} is at {}'.format(
            short(report['head']), branch, short(head))
    return None


def cloud_status_rows(root, task, quiet, notes):
    """(rows, exit code) for one running codex-cloud task."""
    tid, job, previous = task['id'], task.get('job'), (task.get('observation') or {}).get('state')
    if not job:
        print('PROBLEM {}: no Codex Cloud thread id recorded (see {}); {}. {}'.format(
            tid, task.get('cloud_exec_output'), CHECK_WEB, FRESH_ID.format(tid)))
        return [], 1
    report, state, detail = task.get('cloud_result'), 'answered', None
    if not report:
        if not THREAD_ID_RE.fullmatch(job):
            print('PROBLEM {}: {} is not a thread id (submitted before codex exec --cloud); {}, then record finish '
                  'yourself'.format(tid, short_reason(job), CHECK_WEB))
            return [], 1
        state, report, detail = ask_thread(root, task)
    if state == 'running':
        if not quiet:
            print('{}: running ({})'.format(tid, detail))
        changed = previous != 'running' or task.get('cloud_status') != detail
        return ([dict(event='seen', id=tid, cloud_status=detail,
                      observation=executor_observation(CODEX_CLOUD, 'running'))] if changed else []), 0
    if report and report['status'] == 'done':
        state, detail = delivery_problem(root, tid, report) or (state, None)
    if state == 'answered':
        return [finished_row(task, report)], 0
    if notes is not None and state == 'unavailable':
        notes[tid] = 'unavailable'
    print('PROBLEM {}: Codex Cloud thread {} gave no usable result: {}; nothing finished ({})'.format(
        tid, job, detail, CHECK_WEB))
    observation = executor_observation(CODEX_CLOUD, state)
    if report and not task.get('cloud_result'):  # Keep the answer: the next poll only checks origin again.
        return [dict(event='seen', id=tid, cloud_result=report, observation=observation)], 1
    return ([dict(event='observe', id=tid, observation=observation)] if previous != state else []), 1


def finished_row(task, report):
    """The finish event of an answered task (a blocked task is failed, with its reason)."""
    tid, done = task['id'], report['status'] == 'done'
    status = 'done' if done else 'failed'
    said = report['summary'] or 'no summary'
    if done:
        print('{}: done (origin branch {} at {}); next: xq.py codex-cloud-collect --id {}'.format(
            tid, delivery_branch(tid), short(report['head']), tid))
        said = 'Codex Cloud: {}; collect the diff: xq.py codex-cloud-collect --id {}'.format(said, tid)
    else:
        print('{}: failed ({}: {})'.format(tid, report['status'], said))
        said = 'Codex Cloud reported {}: {}'.format(report['status'], said)
    row = dict(event='finish', id=tid, status=status, summary=said, cloud_result=report,
               observation=executor_observation(CODEX_CLOUD, status))
    if done:
        row.update(cloud_branch=delivery_branch(tid), cloud_head=report['head'])
    return dict(row, preserve_closed=True) if task.get('closed') else row


def poll_cloud_tasks(root, tasks, stamp, quiet=False, notes=None):
    rows, code = [], 0
    for task in tasks:
        found, status = cloud_status_rows(root, task, quiet, notes)
        rows += found
        code = max(code, status)
    append_checked(root, rows, stamp)
    return code
