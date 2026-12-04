"""Failed finishes retain bounded, redacted diagnostic tails (offline executor fixtures)."""
import json
import subprocess

import pytest

from test_xq import bridge_result, cancelled_job, q


def failed_companion(q, monkeypatch, log, *, code=23, phase='executing', result_rc=0, stderr='', error_message=''):
    q.assign('local', 'codex', '--job', 'job', '--worktree', str(q.repo))
    monkeypatch.setattr(q.xq.module_of('plugin_binary'), 'plugin_binary', lambda *args, **kwargs: 'companion')
    original = q.xq.run

    def run(argv, **kwargs):
        if argv[0] != 'node':
            return original(argv, **kwargs)
        if argv[2] == 'status':
            job = dict(id='job', status='failed', phase=phase, logFile=str(log))
            if code is not None:
                job['exitCode'] = code
            if error_message:
                job['errorMessage'] = error_message
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(job=job)), '')
        assert argv[2] == 'result'
        return subprocess.CompletedProcess(argv, result_rc, '# Brief header\n', stderr)

    monkeypatch.setattr(q.xq.module_of('run'), 'run', run)


@pytest.mark.parametrize('command', ['poll', 'finish'])
def test_failed_companion_summary_has_exit_and_last_twenty_lines(q, monkeypatch, command):
    log = q.repo / 'job.log'
    log.write_text('\n'.join('diagnostic line {:02d}'.format(i) for i in range(30)) + '\n')
    failed_companion(q, monkeypatch, log)
    args = ('--status', 'failed') if command == 'finish' else ()
    assert q.cli(command, '--id', 'local', *args) == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'exit code 23' in summary
    assert 'diagnostic line 09' not in summary
    assert 'diagnostic line 10' in summary and summary.endswith('diagnostic line 29')
    assert '# Brief header' not in summary


def test_failed_companion_redacts_before_capping(q, monkeypatch):
    log = q.repo / 'job.log'
    token = 'sk-' + 'A' * 80
    log.write_text('x' * 3000 + '\nAuthorization: Bearer ' + token + '\nactual error\n')
    failed_companion(q, monkeypatch, log)
    assert q.cli('poll', '--id', 'local') == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert len(summary) <= 2000 and 'exit code 23' in summary
    assert token not in summary and 'A' * 20 not in summary
    assert '<redacted>' in summary and summary.endswith('actual error')


@pytest.mark.parametrize('command', ['poll', 'finish'])
def test_failed_companion_missing_log_is_explicit(q, monkeypatch, command):
    log = q.repo / 'missing.log'
    failed_companion(q, monkeypatch, log, code=None, phase='launch')
    args = ('--status', 'failed') if command == 'finish' else ()
    assert q.cli(command, '--id', 'local', *args) == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'phase launch' in summary and 'log unavailable:' in summary
    assert str(log) in summary


def test_failed_companion_result_error_still_records_failure_stderr(q, monkeypatch):
    failed_companion(q, monkeypatch, q.repo / 'missing.log', result_rc=1, stderr='worker failed\nreal cause\n')
    assert q.cli('poll', '--id', 'local') == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'exit code 23' in summary and summary.endswith('worker failed\nreal cause')


def test_explicit_finish_summary_is_unchanged(q, monkeypatch):
    q.assign('local', 'codex')
    def no_query(*args, **kwargs):
        pytest.fail('explicit summary must not query an executor')
    monkeypatch.setattr(q.xq.module_of('plugin_binary'), 'plugin_binary', no_query)
    summary = 'Operator diagnosis\nexit code 9: retry exhausted'
    assert q.cli('finish', '--id', 'local', '--status', 'failed', '--summary', summary) == 0
    assert q.xq.state(q.repo)['local']['summary'] == summary


def test_manual_failed_finish_without_job_has_unavailable_summary(q):
    q.assign('local', 'codex')
    assert q.cli('finish', '--id', 'local', '--status', 'failed') == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'phase' in summary and 'log unavailable:' in summary


@pytest.mark.parametrize('archive', [None, 'failed'])
@pytest.mark.parametrize('command', ['poll', 'finish'])
def test_failed_agy_uses_exit_and_log_tail(q, archive, command):
    q.assign('local', 'agy')
    bridge = q.repo / '.agy-bridge'
    result = bridge / 'results/local.md'
    result.parent.mkdir(parents=True)
    result.write_text(bridge_result('local', 17, 'actual bridge failure'))
    if archive:
        job = bridge / 'queue' / archive / 'local.job'
        job.parent.mkdir(parents=True)
        job.write_text('{"name":"local"}')
    log = bridge / 'logs/local.log'
    log.parent.mkdir()
    log.write_text('old output\nAPI_KEY=not-for-ledger\nbridge stderr cause\n')
    args = ('--status', 'failed') if command == 'finish' else ()
    assert q.cli(command, '--id', 'local', *args) == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'exit code 17' in summary and summary.endswith('bridge stderr cause')
    assert 'not-for-ledger' not in summary and '<redacted>' in summary


def test_agy_failed_archive_without_output_reports_unavailable(q):
    q.assign('local', 'agy')
    job = q.repo / '.agy-bridge/queue/failed/local.job'
    job.parent.mkdir(parents=True)
    job.write_text('{"name":"local"}')
    assert q.cli('poll', '--id', 'local') == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'phase' in summary and 'log unavailable:' in summary


def test_closed_failed_companion_retains_diagnostic_tail_and_closure(q, monkeypatch):
    log = q.repo / 'job.log'
    log.write_text('final worker error\n')
    failed_companion(q, monkeypatch, log)
    assert q.cli('close', '--id', 'local', '--reason', 'dropped', '--force') == 0
    assert q.cli('poll', '--id', 'local') == 0
    task = q.xq.state(q.repo)['local']
    assert task['closed'] and task['reason'] == 'dropped' and task['status'] == 'failed'
    assert 'exit code 23' in task['summary'] and task['summary'].endswith('final worker error')


def test_agy_header_diagnostics_survive_long_retained_answer(q):
    q.assign('local', 'agy')
    result = q.repo / '.agy-bridge/results/local.md'
    result.parent.mkdir(parents=True)
    header = ('exit_code: 12\n\n### Attempt 1 (round 1)\nexit_code: 12\nBridge diagnostics:\n' +
              '\n'.join('stderr line {:02d}'.format(i) for i in range(30)) + '\n')
    result.write_text(bridge_result('local', header=header, answer='earlier answer\n' * 40))
    assert q.cli('poll', '--id', 'local') == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert 'exit code 12' in summary and 'stderr line 09' not in summary
    assert 'stderr line 10' in summary and summary.endswith('stderr line 29')
    assert 'earlier answer' not in summary


@pytest.mark.parametrize('kind', ['missing', 'empty', 'directory', 'symlink'])
def test_manual_failed_log_unavailable_is_nonempty_and_bounded(q, kind):
    log = q.repo / 'diagnostic.log'
    if kind == 'empty':
        log.touch()
    elif kind == 'directory':
        log.mkdir()
    elif kind == 'symlink':
        target = q.repo / 'target.log'
        target.write_text('must not follow this link\n')
        log.symlink_to(target)
    summary = q.xq.failed_log_summary(phase='launch', logs=[log])
    assert summary.startswith('phase launch\nlog unavailable: ')
    assert str(log) in summary and len(summary) <= 2000


def test_missing_log_with_sensitive_name_preserves_unavailable_label(q):
    summary = q.xq.failed_log_summary(phase='auth failure', logs=['/missing/token=private-value.log'])
    assert summary.startswith('phase <redacted>\nlog unavailable: ')
    assert 'private-value' not in summary


def test_agy_refusal_keeps_phase_and_redacted_log_tail(q):
    q.assign('local', 'agy')
    cancelled_job(q, 'local')
    log = q.repo / '.agy-bridge/logs/local.log'
    log.parent.mkdir()
    log.write_text('before refusal\nAPI_KEY=never-record\nreal refusal cause\n')
    assert q.cli('poll', '--id', 'local') == 0
    task = q.xq.state(q.repo)['local']
    assert task['not_sent'] and 'result' not in task
    assert task['summary'].startswith('agy job cancelled/refused before sending: ')
    assert task['summary'].endswith('real refusal cause')
    assert 'never-record' not in task['summary']


def test_companion_exception_message_is_used_without_log(q, monkeypatch):
    failed_companion(q, monkeypatch, q.repo / 'missing.log', code=None, phase='failed',
                     error_message='runtime exception\nworker transport closed')
    assert q.cli('poll', '--id', 'local') == 0
    summary = q.xq.state(q.repo)['local']['summary']
    assert summary == 'phase failed\nruntime exception\nworker transport closed'
