"""Read-only executor runs: output verification without a Git delivery."""
import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import load_xq


@pytest.fixture
def r(tmp_path, monkeypatch, isolated_queue_environment):
    repo = (tmp_path / 'repo').resolve()
    repo.mkdir()
    monkeypatch.chdir(repo)
    xq = load_xq()

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull, *args],
                              cwd=str(cwd or repo), capture_output=True, text=True, check=True,
                              timeout=15).stdout.strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    (repo / 'README').write_text('base\n', encoding='utf-8')
    git('add', '.')
    git('commit', '-q', '-m', 'base')
    monkeypatch.setenv('XQ_ROOT', str(repo))
    monkeypatch.setattr(xq.module_of('resource_readings'), 'resource_readings',
                        lambda root: dict(load=0, cpus=2, repo_free_gb=10, temp_free_gb=10))
    monkeypatch.setattr(xq.module_of('live_process_counts'), 'live_process_counts',
                        lambda samples=None: dict(codex=0, agy=0))
    brief = repo / '.agents/briefs/read.md'
    brief.parent.mkdir(parents=True)
    brief.write_text('# Read input\nResult: Return validated JSON.\n\n## Acceptance\n'
                     'Files: result.json\nChecks: schema-validator\nNotes: read-notes.md\n', encoding='utf-8')

    def cli(*args):
        monkeypatch.setattr(sys, 'argv', ['xq', *args])
        return xq.main()

    def assign(*extra, tid='read'):
        return cli('assign', '--id', tid, '--executor', 'codex', '--brief', str(brief), '--read-only', *extra)

    def finish(*extra, status='done'):
        return cli('finish', '--id', 'read', '--status', status, '--summary', 'Returned JSON', *extra)

    def verify(*extra, by='schema-validator', evidence='Output passed schema v1', verdict='pass'):
        return cli('verify', '--id', 'read', '--by', by, '--verdict', verdict, '--evidence', evidence, *extra)

    def configure(**data):
        (repo / '.agents/config.json').write_text(json.dumps(data), encoding='utf-8')

    return SimpleNamespace(**locals())


def test_read_only_lifecycle_has_no_worktree_or_head(r, capsys):
    assert r.assign() == 0
    task = r.xq.state(r.repo)['read']
    assert task['read_only'] is True and task['status'] == 'running'
    assert not task.get('worktree') and not task.get('base')
    assert r.finish() == 0
    assert r.verify() == 0
    task = r.xq.state(r.repo)['read']
    assert task['verdict'] == 'pass' and task['by'] == 'schema-validator'
    assert task['evidence'] == 'Output passed schema v1'
    assert task['read_only'] is True and task.get('verified_at')
    assert not task.get('head') and not task.get('verified_head')
    assert not r.xq.is_open_task(task)
    assert r.cli('status', '--open') == 0
    assert capsys.readouterr().out.strip() == 'no tasks'
    assert r.cli('status', '--id', 'read', '--json') == 0
    assert json.loads(capsys.readouterr().out)['tasks'][0]['read_only'] is True


@pytest.mark.parametrize('verdict', ['pass', 'fixes', 'reject'])
@pytest.mark.parametrize('extra', [(), ('--head', 'not-a-commit'),
                                  ('--ack-sensitive', '--accept-scope', 'schema checked')])
def test_read_only_verification_never_queries_git(r, monkeypatch, verdict, extra):
    r.assign()
    r.finish()
    r.configure(scope_check='enforce')
    scratch = r.tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.chdir(scratch)

    def no_git(*args, **kwargs):
        pytest.fail('read-only verification queried Git')

    # XQ_ROOT is explicit, as when the caller runs from a non-Git scratch directory.
    record = r.xq.module_of('cmd_verify')
    for name in ('adapter_for', 'resolve_commit', 'worktree_git', 'sensitive_review_base',
                 'sensitive_review', 'scope_review'):
        monkeypatch.setattr(record, name, no_git)
    monkeypatch.setattr(r.xq.module_of('run'), 'run', no_git)
    monkeypatch.setattr(r.xq.module_of('git'), 'git', no_git)
    assert r.verify(*extra, verdict=verdict) == 0
    event = r.xq.events(r.repo)[-1]
    assert event['verdict'] == verdict
    assert not any(key in event for key in ('head', 'verified_head', 'sensitive', 'out_of_scope'))


@pytest.mark.parametrize('force', [(), ('--force', '--reason', 'Fixture reconciliation')])
@pytest.mark.parametrize('by,evidence,pattern', [
    (' ', 'checked', 'must be nonempty'), ('validator', '\t', 'must be nonempty'),
    ('CoDeX', 'checked', 'different reader'), ('agy', 'checked', 'different reader'),
    ('cloud', 'checked', 'different reader'),
])
def test_read_only_verification_requires_independent_evidence(r, force, by, evidence, pattern):
    r.assign()
    r.finish()
    with pytest.raises(SystemExit, match=pattern):
        r.verify(*force, by=by, evidence=evidence)
    assert not r.xq.state(r.repo)['read'].get('verdict')


@pytest.mark.parametrize('force', [(), ('--force', '--reason', 'Fixture reconciliation')])
def test_read_only_merge_refused_even_when_forced(r, force):
    r.assign()
    r.finish()
    r.verify()
    with pytest.raises(SystemExit, match='read-only.*nothing to merge'):
        r.cli('merge', '--id', 'read', '--commit', 'not-a-commit', *force)
    assert not r.xq.state(r.repo)['read'].get('merged')


def test_hook_blocks_before_verification_and_is_quiet_after(r, monkeypatch, capsys):
    r.assign()
    r.finish()
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    assert r.cli('hook') == 2
    warning = capsys.readouterr().err
    assert 'finished but not verified: read' in warning
    assert '--head' not in warning
    r.verify()
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    assert r.cli('hook') == 0
    assert capsys.readouterr().err == ''


def test_preflight_counts_running_read_only_run(r, capsys):
    r.configure(limits={'codex': 1})
    assert r.cli('preflight', '--executor', 'codex') == 0
    assert r.assign() == 0
    assert r.cli('preflight', '--executor', 'codex') == 1
    assert 'codex preflight refused' in capsys.readouterr().out
    r.finish()
    assert r.cli('preflight', '--executor', 'codex') == 0


@pytest.mark.parametrize('force', [(), ('--force',)])
@pytest.mark.parametrize('empty', [False, True])
def test_read_only_assignment_refuses_worktree(r, force, empty):
    with pytest.raises(SystemExit, match='--read-only.*--worktree'):
        r.assign('--worktree', '' if empty else str(r.repo), *force)
    assert r.xq.state(r.repo) == {}


def test_read_only_assignment_refuses_job_recorded_for_write_task(r):
    wt = r.repo.parent / 'write-wt'
    r.git('worktree', 'add', '-q', '-b', 'write', str(wt))
    r.cli('assign', '--id', 'write', '--executor', 'codex', '--brief', str(r.brief),
          '--job', 'write-job', '--worktree', str(wt))
    with pytest.raises(SystemExit, match='--read-only.*write task'):
        r.assign('--job', 'write-job', '--force')
    assert 'read' not in r.xq.state(r.repo)


def test_read_only_assignment_can_record_external_job_id(r):
    assert r.assign('--job', 'console-job') == 0
    assert r.xq.state(r.repo)['read']['job'] == 'console-job'
    assert r.finish() == 0
    assert r.verify() == 0


def test_normal_codex_still_requires_worktree_and_commit(r):
    with pytest.raises(SystemExit, match='Codex runs need a worktree'):
        r.cli('assign', '--id', 'write', '--executor', 'codex', '--brief', str(r.brief))
    wt = r.repo.parent / 'write-wt'
    r.git('worktree', 'add', '-q', '-b', 'write', str(wt))
    r.cli('assign', '--id', 'write', '--executor', 'codex', '--brief', str(r.brief), '--worktree', str(wt))
    r.cli('finish', '--id', 'write', '--status', 'done')
    with pytest.raises(SystemExit, match='no recorded commit|no pinned commit|no commit beyond'):
        r.cli('verify', '--id', 'write', '--by', 'reader', '--verdict', 'pass', '--evidence', 'checked')


def test_read_only_failed_run_cannot_pass_without_reconciliation(r):
    r.assign()
    r.finish(status='failed')
    with pytest.raises(SystemExit, match='pass verdict needs a done task'):
        r.verify()
    assert r.verify(verdict='reject') == 0


def test_read_only_mode_is_recorded_per_attempt(r):
    r.assign('--queued')
    assert r.assign() == 0
    r.finish()
    r.verify()
    assert r.assign('--queued') == 0
    assert r.xq.state(r.repo)['read']['read_only'] is True
    r.cli('close', '--id', 'read', '--reason', 'dropped')
    assert r.cli('assign', '--id', 'read', '--executor', 'codex', '--brief', str(r.brief), '--queued') == 0
    assert not r.xq.state(r.repo)['read'].get('read_only')
