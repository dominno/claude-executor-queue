"""Forced review and integration decisions retain a bounded explanation."""
import datetime
import json

import pytest
from test_xq import q


@pytest.mark.parametrize('command', ['verify', 'merge'])
@pytest.mark.parametrize('reason', [None, '', '   ', 'x' * 301, 'two\nlines', 'two\rlines', 'tab\there'])
def test_invalid_force_reason_never_appends(q, command, reason):
    q.assign()
    q.cli('finish', '--id', 'local', '--status', 'done', '--summary', 'ready')
    before = q.xq.events(q.repo)
    args = ['--by', 'reader', '--verdict', 'reject', '--evidence', 'reviewed'] if command == 'verify' else ['--commit', q.base]
    if reason is not None:
        args += ['--reason', reason]
    with pytest.raises(SystemExit):
        q.cli(command, '--id', 'local', '--force', *args)
    assert q.xq.events(q.repo) == before


@pytest.mark.parametrize('reason', ['x', 'é' * 300])
def test_reason_round_trip(q, capsys, reason):
    q.assign()
    q.cli('finish', '--id', 'local', '--status', 'done', '--summary', 'ready')
    q.cli('verify', '--id', 'local', '--by', 'reader', '--verdict', 'reject', '--evidence', 'reviewed',
          '--force', '--reason', reason)
    assert q.xq.events(q.repo)[-1]['force_reason'] == reason
    for command in ['status', 'events']:
        capsys.readouterr()
        q.cli(command, '--id', 'local')
        assert q.xq.display_name(reason) in capsys.readouterr().out
    for command, collection in [('status', 'tasks'), ('events', 'events')]:
        capsys.readouterr()
        q.cli(command, '--id', 'local', '--json')
        assert json.loads(capsys.readouterr().out)[collection][-1]['force_reason'] == reason
    q.cli('merge', '--id', 'local', '--commit', q.base, '--force', '--reason', reason)
    assert q.xq.events(q.repo)[-1]['force_reason'] == reason
    assert q.xq.state(q.repo)['local']['force_reason'] == reason
    capsys.readouterr()
    assert q.cli('hook') == 0
    assert 'no force_reason' not in capsys.readouterr().err


def test_legacy_forced_events_warn_without_blocking(q, capsys):
    q.assign()
    q.xq.append(q.repo, dict(event='finish', id='local', status='done'))
    q.xq.append(q.repo, dict(event='verify', id='local', verdict='reject', force=True))
    q.xq.append(q.repo, dict(event='merge', id='local', commit=q.base, force=True))
    q.xq.append(q.repo, dict(event='close', id='local', reason='dropped'))
    capsys.readouterr()
    assert q.cli('hook') == 0
    warnings = capsys.readouterr().err
    assert 'WARN forced verify for local has no force_reason' in warnings
    assert 'WARN forced merge for local has no force_reason' in warnings


def test_unforced_review_keeps_optional_field_absent(q):
    q.assign()
    q.cli('finish', '--id', 'local', '--status', 'done', '--summary', 'ready')
    q.cli('verify', '--id', 'local', '--by', 'reader', '--verdict', 'reject', '--evidence', 'reviewed')
    assert 'force_reason' not in q.xq.events(q.repo)[-1]



def test_many_legacy_forced_events_collapse_into_one_hook_line(q, capsys):
    q.assign()
    q.xq.append(q.repo, dict(event='finish', id='local', status='done'))
    for _ in range(5):
        q.xq.append(q.repo, dict(event='verify', id='local', verdict='reject', force=True))
    q.xq.append(q.repo, dict(event='close', id='local', reason='dropped'))
    capsys.readouterr()
    assert q.cli('hook') == 0
    warnings = capsys.readouterr().err
    assert 'WARN 5 forced verify/merge events have no force_reason' in warnings
    assert 'WARN forced verify for local has no force_reason' not in warnings


def days_ago(days):
    when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    return when.strftime('%Y-%m-%dT%H:%M:%SZ')


def test_hook_leaves_old_forced_events_to_doctor(q, capsys):
    q.assign()
    q.xq.append(q.repo, dict(event='finish', id='local', status='done'))
    for _ in range(5):
        q.xq.append(q.repo, dict(event='verify', id='local', verdict='reject', force=True, ts=days_ago(8)))
    q.xq.append(q.repo, dict(event='close', id='local', reason='dropped'))
    capsys.readouterr()
    assert q.cli('hook') == 0
    assert 'no force_reason' not in capsys.readouterr().err
    q.cli('doctor', '--offline')
    assert 'NOTE 5 forced verify/merge events older than 7 days have no force_reason' in capsys.readouterr().out


@pytest.mark.parametrize('ts', [days_ago(6), 'not a time', None, 7], ids=['recent', 'unreadable', 'missing', 'number'])
def test_hook_still_names_a_recent_or_undated_event_among_old_ones(q, capsys, ts):
    q.assign()
    q.xq.append(q.repo, dict(event='finish', id='local', status='done'))
    for _ in range(5):
        q.xq.append(q.repo, dict(event='verify', id='local', verdict='reject', force=True, ts=days_ago(30)))
    q.xq.append(q.repo, dict(event='merge', id='local', commit=q.base, force=True, ts=ts))
    q.xq.append(q.repo, dict(event='close', id='local', reason='dropped'))
    capsys.readouterr()
    assert q.cli('hook') == 0
    warnings = capsys.readouterr().err
    assert 'WARN forced merge for local has no force_reason' in warnings
    assert 'forced verify' not in warnings
