"""The pre-commit gate checks the incoming head against current ledger verdicts, offline."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import load_xq


SCRIPT = Path(__file__).resolve().parents[1] / '.claude/skills/executor-queue/scripts/xq.py'


@pytest.fixture
def gate(tmp_path, monkeypatch, isolated_queue_environment):
    repo = tmp_path / 'repo'
    repo.mkdir()
    monkeypatch.chdir(repo)

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull,
                               *args], cwd=cwd or repo, capture_output=True, text=True, check=True,
                              timeout=15).stdout.strip()

    def commit(path, text):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        git('add', '--', path)
        git('commit', '-qm', path)
        return git('rev-parse', 'HEAD')

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    base = commit('README', 'base\n')
    git('checkout', '-qb', 'incoming')
    head = commit('delivery.txt', 'review me\n')
    git('checkout', '-q', 'main')
    commit('main.txt', 'integration\n')
    ledger = repo / '.agents/ledger.jsonl'

    def record(verdict='pass', verified_head=head, tid='task', executor='codex', delivery=head):
        rows = [dict(event='assign', id=tid, executor=executor),
                dict(event='finish', id=tid, status='done', head=delivery),
                dict(event='verify', id=tid, verdict=verdict, verified_head=verified_head,
                     by='reader', evidence='reviewed')]
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with ledger.open('a', encoding='utf-8') as stream:
            stream.writelines(json.dumps(row) + '\n' for row in rows)

    def merge(ref='incoming', cwd=None):
        git('merge', '--no-ff', '--no-commit', ref, cwd=cwd)

    def cli(*args, cwd=None):
        return subprocess.run([sys.executable, str(SCRIPT), 'gate-commit', *args], cwd=cwd or repo,
                              capture_output=True, text=True, timeout=5)

    return SimpleNamespace(**locals())


def test_no_merge_is_silent_and_does_not_read_or_create_ledger(gate):
    # Even invalid queue configuration must not interfere with ordinary commits.
    gate.ledger.parent.mkdir()
    (gate.repo / '.agents/config.json').write_text('invalid json', encoding='utf-8')
    result = gate.cli()
    assert result.returncode == 0
    assert result.stdout == result.stderr == ''
    assert not gate.ledger.exists()


def test_merge_with_passed_head_is_silent(gate):
    gate.record()
    gate.merge()
    result = gate.cli()
    assert result.returncode == 0
    assert result.stdout == result.stderr == ''


@pytest.mark.parametrize('verdict', ['fixes', 'reject', None])
def test_merge_without_pass_prints_matching_task_and_next_command(gate, verdict):
    gate.record(verdict=verdict, verified_head=None)
    gate.merge()
    result = gate.cli()
    assert result.returncode == 1
    message = result.stdout + result.stderr
    assert gate.head[:12] in message
    assert 'task' in message and (verdict or 'none') in message
    assert 'xq.py verify --id task' in message
    assert '--head ' + gate.head in message
    assert 'pass' in message


def test_merge_with_no_task_is_refused(gate):
    gate.merge()
    result = gate.cli()
    assert result.returncode == 1
    message = result.stdout + result.stderr
    assert gate.head[:12] in message
    assert 'no matching task' in message
    assert 'xq.py verify --id <id>' in message
    assert '--head ' + gate.head in message


def test_override_is_an_auditable_event_without_approving_a_task(gate):
    gate.record(verdict='fixes')
    gate.merge()
    result = gate.cli('--allow', 'urgent recovery reviewed by lead')
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in gate.ledger.read_text().splitlines()]
    event = rows[-1]
    assert event['event'] == 'override'
    assert event['reason'] == 'urgent recovery reviewed by lead'
    assert event['head'] == gate.head
    assert event['command'] == 'gate-commit'
    assert event.get('id') and event.get('ts')
    assert load_xq().events(gate.repo)[-1] == event
    assert load_xq().state(gate.repo)['task']['verdict'] == 'fixes'
    assert gate.cli().returncode == 1


@pytest.mark.parametrize('reason', ['', ' \t '])
def test_empty_override_reason_is_refused(gate, reason):
    gate.merge()
    result = gate.cli('--allow', reason)
    assert result.returncode != 0
    assert 'nonempty' in result.stderr
    assert not gate.ledger.exists()


def test_no_merge_override_does_not_write_an_event(gate):
    assert gate.cli('--allow', 'nothing to bypass').returncode == 0
    assert not gate.ledger.exists()


def test_revoked_pass_does_not_approve_merge(gate):
    gate.record()
    gate.record(verdict='fixes')
    gate.merge()
    assert gate.cli().returncode == 1


def test_ancestor_of_passed_head_with_identical_tree_is_accepted(gate):
    gate.git('checkout', '-q', 'incoming')
    gate.git('commit', '--allow-empty', '-qm', 'review annotation')
    verified = gate.git('rev-parse', 'HEAD')
    gate.record(verified_head=verified)
    gate.git('checkout', '-q', 'main')
    gate.merge(gate.head)
    assert gate.cli().returncode == 0


def test_ancestor_with_a_different_tree_is_refused(gate):
    gate.git('checkout', '-q', 'incoming')
    verified = gate.commit('delivery.txt', 'changed after incoming\n')
    gate.record(verified_head=verified)
    gate.git('checkout', '-q', 'main')
    gate.merge(gate.head)
    assert gate.cli().returncode == 1


def test_same_tree_on_unrelated_branch_does_not_approve_merge(gate):
    gate.git('checkout', '-qb', 'unrelated', gate.base)
    gate.git('commit', '--allow-empty', '-qm', 'different ancestry')
    verified = gate.commit('delivery.txt', 'review me\n')
    gate.record(verified_head=verified)
    gate.git('checkout', '-q', 'main')
    gate.merge()
    assert gate.cli().returncode == 1


@pytest.mark.parametrize('executor,path,expected', [
    ('cloud', '.agents/cloud-status/task.json', 0),
    ('cloud', '.agents/cloud-status/unknown.json', 1),
    ('cloud', 'unreviewed.txt', 1),
    ('codex', '.agents/cloud-status/task.json', 1),
])
def test_only_cloud_status_tail_is_exempt(gate, executor, path, expected):
    gate.record(executor=executor)
    gate.git('checkout', '-q', 'incoming')
    gate.commit(path, '{}\n')
    gate.git('checkout', '-q', 'main')
    gate.merge()
    assert gate.cli().returncode == expected


def test_cloud_status_tail_does_not_hide_unreviewed_commits(gate):
    gate.record(executor='cloud')
    gate.git('checkout', '-q', 'incoming')
    gate.commit('delivery.txt', 'unreviewed\n')
    gate.commit('delivery.txt', 'review me\n')
    gate.commit('.agents/cloud-status/task.json', '{}\n')
    gate.git('checkout', '-q', 'main')
    gate.merge()
    assert gate.cli().returncode == 1


def test_pre_commit_hook_stops_an_unverified_merge(gate):
    gate.record(verdict='fixes')
    gate.merge()
    hooks = gate.repo / '.githooks'
    hooks.mkdir()
    hook = hooks / 'pre-commit'
    hook.write_text('#!/bin/sh\nexec {} {} gate-commit\n'.format(
        shlex.quote(sys.executable), shlex.quote(str(SCRIPT))), encoding='utf-8')
    hook.chmod(0o755)
    before = gate.git('rev-parse', 'HEAD')
    result = subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + str(hooks),
                             'commit', '-qm', 'must be refused'], cwd=gate.repo,
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert 'gate-commit refused' in result.stderr
    assert gate.git('rev-parse', 'HEAD') == before
    assert gate.git('rev-parse', 'MERGE_HEAD') == gate.head


def test_gate_checks_current_linked_worktree_merge_head(gate, tmp_path):
    gate.record()
    checkout = tmp_path / 'integration'
    gate.git('worktree', 'add', '-qb', 'integration', str(checkout), 'main')
    gate.merge(cwd=checkout)
    assert gate.cli(cwd=checkout).returncode == 0
    # The primary checkout has no merge, even though its linked worktree does.
    assert gate.cli().returncode == 0


def test_configured_ledger_is_used(gate):
    gate.record()
    destination = gate.repo / '.agents/custom.jsonl'
    gate.ledger.rename(destination)
    (gate.repo / '.agents/config.json').write_text(json.dumps({'ledger': '.agents/custom.jsonl'}))
    gate.merge()
    assert gate.cli().returncode == 0


@pytest.mark.parametrize('stale_count', [1, 5000])
def test_gate_history_queries_only_candidate_heads(monkeypatch, tmp_path, stale_count):
    xq = load_xq()
    head, parent, tree = 'a' * 40, 'b' * 40, 'c' * 40
    stale = {'{:040x}'.format(i + 1) for i in range(stale_count)}
    candidates = stale | {head}
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        assert '--batch-all-objects' not in argv
        assert len(calls) <= 2, 'history queries must not run Git once per task'
        assert kwargs['cwd'] == tmp_path
        # The first query filters missing heads; the second reads history edges.
        if len(calls) == 1:
            assert argv == ['git', 'cat-file', '--batch-check=%(objectname)']
            assert set(kwargs['input'].splitlines()) == candidates
            assert kwargs['input'].endswith('\n')
            output = head + '\n' + ''.join(sha + ' missing\n' for sha in sorted(stale))
        else:
            output = '{} {} {}\n{} {}\n'.format(head, tree, parent, parent, tree)
        return subprocess.CompletedProcess(argv, 0, output, '')

    monkeypatch.setattr(xq.module_of('run'), 'run', fake_run)
    assert xq.gate_history(tmp_path, candidates) == (
        {head: tree, parent: tree}, {head: [parent], parent: []}, {parent: [head]})
    assert len(calls) == 2
    assert '--ignore-missing' in calls[1]
    assert head in calls[1]
    assert stale.isdisjoint(calls[1])


def test_missing_heads_do_not_hide_a_passed_descendant(gate):
    gate.record(tid='pruned', verified_head='0' * 40)
    gate.git('checkout', '-q', 'incoming')
    gate.git('commit', '--allow-empty', '-qm', 'review annotation')
    gate.record(verified_head=gate.git('rev-parse', 'HEAD'))
    gate.git('checkout', '-q', 'main')
    gate.merge(gate.head)
    result = gate.cli()
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ''


def test_failed_candidate_query_stops_before_reading_history(monkeypatch, tmp_path):
    xq = load_xq()
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, '', 'object lookup failed')

    monkeypatch.setattr(xq.module_of('run'), 'run', fake_run)
    with pytest.raises(SystemExit, match='git cat-file failed: object lookup failed'):
        xq.gate_history(tmp_path, {'a' * 40})
    assert len(calls) == 1


def test_large_ledger_uses_bounded_git_calls(gate, monkeypatch):
    gate.ledger.parent.mkdir()
    # Distinct stale passed heads ensure a scan cannot invoke Git once per task.
    rows = [dict(event='verify', id='old{}'.format(i), verdict='pass', verified_head='{:040x}'.format(i + 1))
            for i in range(5000)]
    gate.ledger.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    gate.merge()
    xq = load_xq()
    real_run = xq.run
    calls = []

    def counted(argv, **kwargs):
        calls.append(argv)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(xq.module_of('run'), 'run', counted)
    monkeypatch.setattr(sys, 'argv', ['xq', 'gate-commit'])
    start = time.monotonic()
    assert xq.main() == 1
    assert time.monotonic() - start < 1
    assert len(calls) <= 6
