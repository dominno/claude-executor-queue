"""Regression coverage for superseded tasks, stuck summaries and quiet prune receipts."""
import io
import json
import sys

import pytest

from test_xq_prune import p  # Reuse the offline temporary-repository/worktree fixture.


def rejected_task(p, wt, tid='old', verdict='fixes'):
    p.task(wt, status='unverified', tid=tid)
    p.xq.append(p.repo, dict(event='verify', id=tid, verdict=verdict, by='reader', evidence='needs replacement'))


def prune_receipts(p):
    return list((p.repo / '.agents/review/prune').glob('*.json'))


@pytest.mark.parametrize('verdict', ['fixes', 'reject'])
@pytest.mark.parametrize('command', ['verify', 'close'])
def test_superseded_closes_once_and_frees_worktree_for_prune(p, verdict, command):
    wt = p.wt()
    rejected_task(p, wt, verdict=verdict)
    p.task(wt, tid='replacement')
    before = len(p.xq.events(p.repo))
    args = ('--verdict', 'superseded', '--by', 'replacement') if command == 'verify' else (
        '--reason', 'superseded-by:replacement')
    assert p.cli(command, '--id', 'old', *args) == 0
    event, = p.xq.events(p.repo)[before:]
    assert event['event'] == 'close'
    assert event['reason'] == 'superseded-by:replacement'
    task = p.xq.state(p.repo)['old']
    assert task['closed'] and task['verdict'] == verdict
    assert p.cli('prune', '--execute') == 0
    assert not wt.exists()


@pytest.mark.parametrize('problem,match', [
    ('self', 'itself'), ('unknown', 'not in the ledger'), ('unmerged', 'merged'),
    ('not-reviewed', 'fixes/reject'), ('pass', 'fixes/reject'), ('running', 'needs a'),
])
def test_superseded_refuses_invalid_replacements_without_an_event(p, problem, match):
    wt = p.wt()
    rejected_task(p, wt)
    p.task(wt, tid='replacement', status='verified' if problem == 'unmerged' else 'merged')
    target = 'OLD' if problem == 'self' else 'missing' if problem == 'unknown' else 'replacement'
    if problem in ('not-reviewed', 'pass', 'running'):
        p.task(wt, tid='old', status={'not-reviewed': 'unverified', 'pass': 'verified', 'running': 'running'}[problem])
    before = p.xq.events(p.repo)
    with pytest.raises(SystemExit, match=match):
        p.cli('verify', '--id', 'old', '--verdict', 'superseded', '--by', target)
    assert p.xq.events(p.repo) == before
    assert wt.exists()


def test_other_verdicts_still_require_evidence(p):
    wt = p.wt()
    p.task(wt, status='unverified')
    with pytest.raises(SystemExit, match='--by and --evidence must be nonempty'):
        p.cli('verify', '--id', 't', '--verdict', 'reject', '--by', 'reader')


def test_stuck_task_is_listed_by_prune_and_hook_without_per_task_git(p, capsys):
    wt = p.wt()
    rejected_task(p, wt)
    p.clock[0] += 48 * 3600
    assert p.cli('prune') == 0
    assert 'stuck tasks: old' in capsys.readouterr().out
    receipt, = prune_receipts(p)
    assert json.loads(receipt.read_text())['stuck_tasks'] == ['old']
    p.monkeypatch.setenv('XQ_ROOT', str(p.repo))
    real_run = p.xq.run
    calls = []

    def run(argv, **kwargs):
        if argv[0] == 'git':
            calls.append(argv)
        return real_run(argv, **kwargs)

    p.monkeypatch.setattr(p.xq.module_of('run'), 'run', run)
    p.monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    assert p.cli('hook') == 2
    assert 'stuck tasks: old' in capsys.readouterr().err
    first_calls = len(calls)
    for number in range(10):
        rejected_task(p, wt, tid='old-' + str(number))
    calls.clear()
    p.monkeypatch.setattr(sys, 'stdin', io.StringIO('{"stop_hook_active": true}'))
    assert p.cli('hook') == 0
    assert len(calls) == first_calls
    assert 'stuck tasks: old' in capsys.readouterr().err
    assert p.cli('status', '--open') == 0
    assert len(calls) == first_calls  # Status remains ledger-only after root discovery.


@pytest.mark.parametrize('kind', ['young', 'unmerged', 'closed', 'merged', 'missing'])
def test_stuck_summary_excludes_ineligible_tasks(p, kind, capsys):
    wt = p.wt()
    rejected_task(p, wt)
    p.clock[0] += 48 * 3600
    if kind == 'young':
        p.clock[0] -= 48 * 3600
    elif kind == 'unmerged':
        (wt / 'tracked').write_text('unique')
        p.git('add', '.', cwd=wt)
        p.git('commit', '-qm', 'unmerged', cwd=wt)
    elif kind == 'closed':
        p.cli('close', '--id', 'old', '--reason', 'rejected')
    elif kind == 'merged':
        p.task(wt, tid='old')
    else:
        p.git('worktree', 'remove', str(wt))
    assert p.cli('prune') == 0
    assert 'stuck tasks:' not in capsys.readouterr().out
    p.monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    p.cli('hook')
    assert 'stuck tasks:' not in capsys.readouterr().err


@pytest.mark.parametrize('execute', [False, True])
def test_two_prunes_without_changed_decisions_write_one_receipt(p, execute, capsys):
    wt = p.wt()
    rejected_task(p, wt)
    args = ('--execute',) if execute else ()
    assert p.cli('prune', *args) == 0
    path, = prune_receipts(p)
    content, stamp = path.read_bytes(), path.stat().st_mtime_ns
    p.clock[0] += 6 * 3600
    assert p.cli('prune', *args) == 0
    assert prune_receipts(p) == [path]
    assert path.read_bytes() == content and path.stat().st_mtime_ns == stamp
    assert 'unchanged' in capsys.readouterr().out
    p.cli('close', '--id', 'old', '--reason', 'rejected')
    assert p.cli('prune', *args) == 0
    assert len(prune_receipts(p)) == 2
    assert wt.exists() is not execute


def test_changed_prune_mode_gets_a_new_receipt(p):
    rejected_task(p, p.wt())
    assert p.cli('prune') == 0
    assert p.cli('prune', '--execute') == 0
    assert len(prune_receipts(p)) == 2


@pytest.mark.parametrize('guard', ['dirty', 'running'])
def test_superseded_worktree_still_needs_cleanup_safety_checks(p, guard):
    wt = p.wt()
    rejected_task(p, wt)
    p.task(wt, tid='replacement')
    assert p.cli('verify', '--id', 'old', '--verdict', 'superseded', '--by', 'replacement') == 0
    if guard == 'dirty':
        (wt / 'tracked').write_text('must survive')
    else:
        p.task(wt, tid='running', status='running')
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()


def test_stuck_uses_head_commit_age_and_writes_on_threshold_change(p):
    wt = p.wt()
    rejected_task(p, wt)
    committed = int(p.git('show', '-s', '--format=%ct', p.base))
    p.clock[0] = committed + 48 * 3600
    assert p.cli('prune') == 0
    first, = prune_receipts(p)
    assert json.loads(first.read_text())['stuck_tasks'] == []
    p.clock[0] += 1
    assert p.cli('prune') == 0
    assert len(prune_receipts(p)) == 2
    second, = [path for path in prune_receipts(p) if path != first]
    assert json.loads(second.read_text())['stuck_tasks'] == ['old']


def test_interrupted_removal_plan_is_not_reused_as_a_completed_receipt(p):
    wt = p.wt()
    # Simulate interruption after the full plan was fsynced, before Git removal.
    def interrupted(*args, **kwargs):
        raise OSError('interrupted removal')

    real_remove = p.xq.prune_remove
    p.monkeypatch.setattr(p.xq.module_of('prune_remove'), 'prune_remove', interrupted)
    with pytest.raises(SystemExit, match='interrupted removal'):
        p.cli('prune', '--execute')
    assert wt.exists()
    p.monkeypatch.setattr(p.xq.module_of('prune_remove'), 'prune_remove', real_remove)
    assert p.cli('prune', '--execute') == 0
    assert not wt.exists()
    assert len(prune_receipts(p)) == 2
