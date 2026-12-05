"""Pruning uses real temporary Git worktrees; host probes are deterministic and offline."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import load_xq


@pytest.fixture
def p(tmp_path, monkeypatch, isolated_queue_environment):
    repo = (tmp_path / 'repo').resolve()
    repo.mkdir()
    monkeypatch.chdir(repo)
    xq = load_xq()

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull,
                               *args], cwd=cwd or repo, capture_output=True, text=True, check=True).stdout.strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    (repo / '.gitignore').write_text('.agents/\nignored/\n', encoding='utf-8')
    (repo / 'tracked').write_text('base', encoding='utf-8')
    git('add', '.')
    git('commit', '-qm', 'base')
    base = git('rev-parse', 'HEAD')
    settings = dict(main='main', prune={})

    def configure(**extra):
        settings.update(extra)
        (repo / '.agents').mkdir(exist_ok=True)
        (repo / '.agents/config.json').write_text(json.dumps(settings), encoding='utf-8')

    configure()
    clock = [time.time() + 13 * 3600]
    # Patch only prune's clock, not Git or the ledger's locking clock.
    if hasattr(xq, 'prune_clock'):
        monkeypatch.setattr(xq.module_of('prune_clock'), 'prune_clock', lambda: clock[0])
    real_run = xq.run
    lsof = SimpleNamespace(returncode=0, stdout='p1\nn/\n', stderr='')

    def run(argv, **kwargs):
        return lsof if argv[0] == 'lsof' else real_run(argv, **kwargs)

    monkeypatch.setattr(xq.module_of('run'), 'run', run)
    readings = dict(load=0, cpus=2, repo_free_gb=10, temp_free_gb=10)
    monkeypatch.setattr(xq.module_of('resource_readings'), 'resource_readings', lambda root: readings.copy())
    monkeypatch.setattr(xq.module_of('live_process_counts'), 'live_process_counts',
                        lambda samples=None: dict(codex=0, agy=0))

    def cli(*args):
        monkeypatch.setattr(sys, 'argv', ['xq', *args])
        return xq.main()

    def wt(name='wt'):
        path = tmp_path / name
        git('worktree', 'add', '-qb', 'xq/' + name.replace(' ', '-'), str(path), 'main')
        return path

    def task(path, status='merged', tid='t'):
        xq.append(repo, dict(event='assign', id=tid, executor='codex', worktree=str(path), base=base,
                            queued=status == 'queued'))
        if status == 'queued':
            return
        if status != 'running':
            xq.append(repo, dict(event='finish', id=tid, status='done', summary='fixture'))
        if status in ('verified', 'merged'):
            xq.append(repo, dict(event='verify', id=tid, verdict='pass', by='reader',
                                head=base, verified_head=base))
        if status == 'merged':
            xq.append(repo, dict(event='merge', id=tid, commit=base))

    def receipt():
        files = list((repo / settings['prune'].get('receipt_dir', '.agents/review/prune')).glob('*.json'))
        assert len(files) == 1
        return json.loads(files[0].read_text(encoding='utf-8'))

    return SimpleNamespace(**locals())


def test_dry_run_then_execute_keeps_main_and_branch_and_writes_receipt(p, capsys):
    wt = p.wt()
    assert p.cli('prune') == 0
    assert wt.exists()
    assert 'would remove' in capsys.readouterr().out
    assert p.receipt()['execute'] is False
    for file in (p.repo / '.agents/review/prune').glob('*.json'):
        file.unlink()
    assert p.cli('prune', '--execute') == 0
    assert not wt.exists()
    assert p.repo.exists()
    assert p.git('rev-parse', 'xq/wt') == p.base
    rows = p.receipt()['worktrees']
    assert next(r for r in rows if r['path'] == str(wt))['decision'] == 'removed'
    assert next(r for r in rows if r['path'] == str(p.repo))['decision'] == 'keep'


@pytest.mark.parametrize('rule,reason', [
    ('unmerged', 'ancestor'), ('dirty', 'changes'), ('staged', 'changes'),
    ('hidden', 'changes'), ('untracked', 'untracked'), ('locked', 'locked'),
    ('keep', 'keep list'), ('cwd', 'cwd'), ('process', 'cwd'), ('probe', 'lsof'),
    ('recent', 'idle'), ('created', 'idle'), ('unverified', 'unverified'),
    ('running', 'active'), ('queued', 'active'), ('project', 'keep_if_command'), ('missing-command', 'keep_if_command'),
    ('nested', 'worktree'),
])
def test_each_keep_rule(p, rule, reason, capsys):
    wt = p.wt()
    if rule == 'unmerged':
        (wt / 'new').write_text('new')
        p.git('add', '.', cwd=wt)
        p.git('commit', '-qm', 'unmerged', cwd=wt)
    elif rule in ('dirty', 'hidden', 'staged'):
        if rule == 'hidden':
            p.git('update-index', '--skip-worktree', 'tracked', cwd=wt)
        (wt / 'tracked').write_text('edited')
        if rule == 'staged':
            p.git('add', 'tracked', cwd=wt)
    elif rule == 'untracked':
        (wt / 'unique').write_text('preserve')
    elif rule == 'locked':
        p.git('worktree', 'lock', str(wt))
    elif rule == 'keep':
        (p.repo / 'keep.txt').write_text('# protected\n' + str(wt) + '\n')
        p.configure(prune=dict(keep_file='keep.txt'))
    elif rule == 'cwd':
        p.monkeypatch.chdir(wt)
    elif rule == 'process':
        p.lsof.stdout = 'p42\nn' + str(wt / 'child') + '\n'
    elif rule == 'probe':
        p.lsof.returncode = 1
        p.lsof.stderr = 'denied'
    elif rule == 'recent':
        os.utime(wt / 'tracked', (p.clock[0], p.clock[0]))
    elif rule == 'created':
        p.clock[0] -= 11 * 3600
        for path in (wt, wt / '.git', wt / '.gitignore', wt / 'tracked'):
            os.utime(path, (p.clock[0] - 24 * 3600,) * 2)
    elif rule in ('unverified', 'running', 'queued'):
        p.task(wt, status=rule)
    elif rule in ('project', 'missing-command'):
        command = [sys.executable, '-c', 'raise SystemExit(1)'] if rule == 'project' else ['xq-no-such-command']
        p.configure(prune=dict(keep_if_command=command))
    elif rule == 'nested':
        p.git('worktree', 'add', '-qb', 'xq/nested', str(wt / 'nested'), 'main')
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()
    assert reason in capsys.readouterr().out


@pytest.mark.parametrize('status,removed', [('merged', True), ('verified', False),
                                         ('unverified', False), ('running', False)])
def test_pressure_shortens_idle_only_for_merged_tasks(p, status, removed):
    wt = p.wt()
    p.clock[0] -= 11 * 3600
    p.task(wt, status=status)
    p.readings['repo_free_gb'] = 1
    assert p.cli('prune', '--execute') == 0
    assert wt.exists() is not removed
    assert p.receipt()['pressure'] is True


@pytest.mark.parametrize('pressure', [False, True])
@pytest.mark.parametrize('metadata', ['index', 'HEAD', 'logs/HEAD', 'refs/heads/scratch', '.git', 'directory'])
def test_recent_git_metadata_does_not_reset_idle(p, pressure, metadata):
    wt = p.wt()
    p.task(wt)
    if pressure:
        p.clock[0] -= 11 * 3600
        p.readings['repo_free_gb'] = 1
    gitdir = Path(p.git('rev-parse', '--absolute-git-dir', cwd=wt))
    index = gitdir / 'index'
    before = index.read_bytes()
    # A clean status really refreshes the index after an older work-file timestamp.
    old = p.clock[0] - 24 * 3600
    os.utime(wt / 'tracked', (old, old))
    assert p.git('status', '--porcelain', cwd=wt) == ''
    assert index.read_bytes() != before
    if metadata == '.git':
        path = wt / '.git'
    elif metadata == 'directory':
        path = gitdir
    else:
        path = gitdir / metadata
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(p.base + '\n')
    os.utime(path, (p.clock[0], p.clock[0]))
    assert p.cli('prune', '--execute') == 0
    assert not wt.exists()
    assert p.receipt()['pressure'] is pressure
    assert next(r for r in p.receipt()['worktrees'] if r['path'] == str(wt))['decision'] == 'removed'


@pytest.mark.parametrize('pressure', [False, True])
@pytest.mark.parametrize('name', ['tracked', 'new file\nwith newline'])
def test_recent_work_file_keeps_idle_worktree(p, pressure, name, capsys):
    wt = p.wt()
    p.task(wt)
    if pressure:
        p.clock[0] -= 11 * 3600
        p.readings['repo_free_gb'] = 1
    path = wt / name
    if name != 'tracked':
        path.write_text('unique work')
    recent = p.clock[0] - 0.5 * 3600
    os.utime(path, (recent, recent))
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()
    assert 'creation or modification is below' in capsys.readouterr().out


@pytest.mark.parametrize('pressure', [False, True])
@pytest.mark.parametrize('ignore_source', ['gitignore', 'exclude'])
@pytest.mark.parametrize('name', ['scratch', 'render file\nwith newline'])
def test_recent_ignored_file_keeps_idle_worktree(p, pressure, ignore_source, name, capsys):
    wt = p.wt()
    p.task(wt)
    if pressure:
        p.clock[0] -= 11 * 3600
        p.readings['repo_free_gb'] = 1
    directory_name = 'ignored' if ignore_source == 'gitignore' else 'local-scratch'
    if ignore_source == 'exclude':
        (p.repo / '.git/info/exclude').write_text(directory_name + '/\n')
    directory = wt / directory_name
    directory.mkdir()
    scratch = directory / name
    scratch.write_text('generated output')
    recent = p.clock[0] - 0.5 * 3600
    os.utime(scratch, (recent, recent))
    assert p.git('status', '--porcelain', cwd=wt) == ''
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()
    assert scratch.read_text() == 'generated output'
    assert 'creation or modification is below' in capsys.readouterr().out
    row = next(r for r in p.receipt()['worktrees'] if r['path'] == str(wt))
    assert row['decision'] == 'keep'
    assert 'idle hours' in row['reason']


def test_recent_directory_mtimes_do_not_reset_idle(p):
    wt = p.wt()
    (wt / 'ignored').mkdir()
    for path in (wt, wt / 'ignored'):
        os.utime(path, (p.clock[0], p.clock[0]))
    assert p.cli('prune', '--execute') == 0
    assert not wt.exists()


@pytest.mark.parametrize('pressure', [False, True])
def test_deleted_tracked_file_is_refused_as_not_clean(p, pressure, capsys):
    wt = p.wt()
    p.task(wt)
    if pressure:
        p.clock[0] -= 11 * 3600
        p.readings['repo_free_gb'] = 1
    (wt / 'tracked').unlink()
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()
    out = capsys.readouterr().out
    assert 'non-ignored changes or untracked files' in out
    assert 'safety check unavailable' not in out
    row = next(r for r in p.receipt()['worktrees'] if r['path'] == str(wt))
    assert row['decision'] == 'keep'
    assert row['reason'] == 'non-ignored changes or untracked files'


@pytest.mark.parametrize('recent_link', [False, True])
def test_ignored_symlink_uses_own_mtime_without_following_target(p, recent_link):
    wt = p.wt()
    (wt / 'ignored').mkdir()
    target = wt.parent / 'external-work'
    target.mkdir()
    output = target / 'render'
    output.write_text('external render')
    os.utime(output, (p.clock[0], p.clock[0]))
    os.utime(target, (p.clock[0], p.clock[0]))
    link = wt / 'ignored/link'
    link.symlink_to(target, target_is_directory=True)
    stamp = p.clock[0] if recent_link else p.clock[0] - 24 * 3600
    os.utime(link, (stamp, stamp), follow_symlinks=False)
    assert p.cli('prune', '--execute') == 0
    assert wt.exists() is recent_link
    assert output.read_text() == 'external render'


def test_ignored_scratch_and_successful_project_check_are_removable(p):
    wt = p.wt('with space')
    (wt / 'ignored').mkdir()
    (wt / 'ignored/scratch').write_text('render')
    p.configure(prune=dict(receipt_dir='receipts', keep_if_command=[
        sys.executable, '-c', 'import pathlib,sys; assert pathlib.Path(sys.argv[1]).name == "with space"']))
    assert p.cli('prune', '--execute') == 0
    assert not wt.exists()
    assert p.receipt()['execute'] is True


def test_explicit_idle_override(p):
    wt = p.wt()
    p.clock[0] -= 11 * 3600
    assert p.cli('prune', '--execute', '--min-idle-hours', '1') == 0
    assert not wt.exists()


@pytest.mark.parametrize('recover,enabled', [(True, True), (False, True), (True, False)])
def test_preflight_prunes_once_and_rechecks_disk(p, recover, enabled, capsys):
    wt = p.wt()
    launch = p.wt('launch')
    p.task(wt)
    p.clock[0] -= 11 * 3600
    p.configure(prune=dict(auto_on_pressure=enabled))
    calls = []

    def readings(root):
        calls.append(root)
        return dict(load=0, cpus=2, repo_free_gb=10 if recover and not wt.exists() else 1, temp_free_gb=10)

    p.monkeypatch.setattr(p.xq.module_of('resource_readings'), 'resource_readings', readings)
    if not recover:
        (wt / 'unique').write_text('keep')
    assert p.cli('preflight', '--executor', 'codex', '--worktree', str(launch)) == (0 if recover and enabled else 1)
    assert wt.exists() is not (recover and enabled)
    assert launch.exists()
    out = capsys.readouterr().out
    if enabled:
        assert 'prune' in out and 'repo free' in out
        assert p.receipt()['pressure'] is True
    else:
        assert not (p.repo / '.agents/review/prune').exists()


@pytest.mark.parametrize('prune', [None, [], {'idle_hours': -1}, {'pressure_idle_hours': True},
                                  {'idle_hours': float('inf')}, {'auto_on_pressure': 'true'},
                                  {'on_merge': 'true'}, {'on_merge': 1}, {'on_merge': None},
                                  {'keep_file': '../keep'}, {'receipt_dir': '/tmp/receipts'},
                                  {'keep_if_command': []}])
def test_invalid_prune_config_refuses(p, prune):
    p.configure(prune=prune)
    with pytest.raises(SystemExit, match='prune'):
        p.cli('prune')


@pytest.mark.parametrize('problem', ['missing-keep', 'symlink-keep', 'empty-probe', 'warning-probe', 'escaped-probe'])
def test_uncertain_safety_evidence_keeps_worktree(p, problem):
    wt = p.wt()
    if problem.endswith('keep'):
        p.configure(prune=dict(keep_file='keep.txt'))
        if problem == 'symlink-keep':
            (p.repo / 'keep.txt').symlink_to(p.repo / 'tracked')
    elif problem == 'empty-probe':
        p.lsof.stdout = ''
    elif problem == 'escaped-probe':
        p.lsof.stdout = 'p42\nn/path/escaped\\x0aname\n'
    else:
        p.lsof.stderr = 'WARNING: partial process listing'
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()


@pytest.mark.parametrize('pressure,status', [(False, 'merged'), (True, 'verified')])
def test_young_worktree_without_pressure_eligibility_stays(p, pressure, status):
    wt = p.wt()
    p.task(wt, status=status)
    p.clock[0] -= 11 * 3600
    p.readings['temp_free_gb'] = 1 if pressure else 10
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()


def test_pressure_keeps_unmerged_head_and_worktree_younger_than_one_hour(p):
    young = p.wt('young')
    unmerged = p.wt('unmerged')
    p.task(young, tid='young')
    p.task(unmerged, tid='unmerged')
    (unmerged / 'new').write_text('new')
    p.git('add', '.', cwd=unmerged)
    p.git('commit', '-qm', 'unique commit', cwd=unmerged)
    p.clock[0] -= 12.5 * 3600
    p.readings['repo_free_gb'] = 1
    assert p.cli('prune', '--execute') == 0
    assert young.exists() and unmerged.exists()


def test_an_unverified_second_assignment_blocks_pressure_cleanup(p):
    wt = p.wt()
    p.task(wt, tid='merged')
    p.task(wt, status='unverified', tid='pending')
    p.readings['repo_free_gb'] = 1
    assert p.cli('prune', '--execute') == 0
    assert wt.exists()


def test_project_command_cannot_dirty_tree_then_allow_removal(p):
    wt = p.wt()
    p.configure(prune=dict(keep_if_command=[sys.executable, '-c',
        'import pathlib,sys; (pathlib.Path(sys.argv[1]) / "tracked").write_text("changed")']))
    assert p.cli('prune', '--execute') == 0
    assert wt.exists() and (wt / 'tracked').read_text() == 'changed'


def test_git_remove_failure_is_receipted_without_force(p):
    wt = p.wt()
    real_run = p.xq.run

    def refuse(argv, **kwargs):
        if 'worktree' in argv and 'remove' in argv:
            assert '--force' not in argv
            return SimpleNamespace(returncode=1, stdout='', stderr='busy')
        return real_run(argv, **kwargs)

    p.monkeypatch.setattr(p.xq.module_of('run'), 'run', refuse)
    assert p.cli('prune', '--execute') == 1
    assert wt.exists()
    assert next(r for r in p.receipt()['worktrees'] if r['path'] == str(wt))['decision'] == 'error'


def test_receipt_failure_prevents_deletion(p):
    wt = p.wt()

    def no_receipt(*args, **kwargs):
        raise OSError('disk full')

    p.monkeypatch.setattr(p.xq.module_of('write_prune_receipt'), 'write_prune_receipt', no_receipt)
    with pytest.raises(SystemExit, match='disk full'):
        p.cli('prune', '--execute')
    assert wt.exists()


def test_preflight_protects_an_old_eligible_launch_worktree(p):
    launch = p.wt()
    p.task(launch)
    p.configure(prune=dict(auto_on_pressure=True))
    p.readings['repo_free_gb'] = 1
    assert p.cli('preflight', '--executor', 'codex', '--worktree', str(launch)) == 1
    assert launch.exists()


@pytest.mark.parametrize('on_merge', [None, True, False])
def test_merge_removes_only_its_worktree_and_keeps_branch(p, on_merge, capsys):
    wt = p.wt('with space')
    other = p.wt('other')
    p.task(wt, status='verified')
    if on_merge is not None:
        p.configure(prune=dict(on_merge=on_merge, receipt_dir='receipts'))
    # A merge skips idle even for a newly created tree with future work-file timestamps.
    os.utime(wt / 'tracked', (p.clock[0] + 3600,) * 2)
    assert p.cli('merge', '--id', 't', '--commit', p.base) == 0
    assert p.xq.state(p.repo)['t']['merged'] == p.base
    assert other.exists()
    assert p.git('rev-parse', 'xq/with-space') == p.base
    out = capsys.readouterr().out
    if on_merge is False:
        assert wt.exists()
        assert 'worktree ' not in out
        assert not (p.repo / 'receipts').exists()
    else:
        assert not wt.exists()
        receipt = p.receipt()
        assert receipt['execute'] is True
        assert receipt['main'] == p.base
        assert len(receipt['worktrees']) == 1
        assert receipt['worktrees'][0]['decision'] == 'removed'
        directory = p.repo / p.settings['prune'].get('receipt_dir', '.agents/review/prune')
        path, = directory.glob('*.json')
        assert f'worktree removed {wt} (receipt {path})' in out


@pytest.mark.parametrize('rule,reason', [
    ('dirty', 'changes'), ('process', 'process cwd'), ('cwd', 'protected cwd'),
    ('primary', 'primary checkout'), ('keep', 'keep list'), ('locked', 'locked'),
    ('unmerged', 'ancestor'), ('running', 'active task'), ('queued', 'active task'),
    ('unverified', 'unverified task'), ('verified', 'open task'), ('probe', 'lsof'),
])
def test_merge_records_even_when_worktree_is_kept(p, rule, reason, capsys):
    wt = p.repo if rule == 'primary' else p.wt()
    p.task(wt, status='verified')
    if rule == 'dirty':
        (wt / 'tracked').write_text('edited')
    elif rule == 'process':
        p.lsof.stdout = 'p42\nn' + str(wt / 'child') + '\n'
    elif rule == 'cwd':
        p.monkeypatch.chdir(wt)
    elif rule == 'keep':
        (p.repo / 'keep.txt').write_text(str(wt) + '\n')
        p.configure(prune=dict(keep_file='keep.txt'))
    elif rule == 'locked':
        p.git('worktree', 'lock', str(wt))
    elif rule == 'unmerged':
        (wt / 'tracked').write_text('unique commit')
        p.git('add', '.', cwd=wt)
        p.git('commit', '-qm', 'unmerged', cwd=wt)
    elif rule in ('running', 'queued', 'unverified', 'verified'):
        p.task(wt, status=rule, tid='other')
    elif rule == 'probe':
        p.lsof.returncode = 1
    assert p.cli('merge', '--id', 't', '--commit', p.base) == 0
    assert p.xq.state(p.repo)['t']['merged'] == p.base
    assert wt.exists()
    out = capsys.readouterr().out
    assert 'worktree kept: ' in out
    assert reason in out
    row, = p.receipt()['worktrees']
    assert row['decision'] == 'keep'
    assert reason in row['reason']


@pytest.mark.parametrize('failure', ['remove', 'receipt', 'final-receipt', 'decision', 'config'])
def test_cleanup_failure_never_fails_a_recorded_merge(p, failure, capsys):
    wt = p.wt()
    p.task(wt, status='verified')
    real_run = p.xq.run
    real_write = p.xq.write_prune_receipt

    def refuse(argv, **kwargs):
        if 'worktree' in argv and 'remove' in argv:
            assert '--force' not in argv
            assert p.xq.state(p.repo)['t']['merged'] == p.base
            return SimpleNamespace(returncode=1, stdout='', stderr='busy')
        return real_run(argv, **kwargs)

    def no_receipt(*args, **kwargs):
        if failure == 'receipt' or not wt.exists():
            raise OSError('disk full')
        return real_write(*args, **kwargs)

    def broken_decision(*args, **kwargs):
        raise RuntimeError('probe failed')

    def broken_config(*args, **kwargs):
        raise SystemExit('cannot read config')

    if failure == 'remove':
        p.monkeypatch.setattr(p.xq.module_of('run'), 'run', refuse)
    elif failure in ('receipt', 'final-receipt'):
        p.monkeypatch.setattr(p.xq.module_of('write_prune_receipt'), 'write_prune_receipt', no_receipt)
    elif failure == 'decision':
        p.monkeypatch.setattr(p.xq.module_of('prune_decision'), 'prune_decision', broken_decision)
    else:
        p.monkeypatch.setattr(p.xq.module_of('prune_decision'), 'config', broken_config)
    assert p.cli('merge', '--id', 't', '--commit', p.base) == 0
    assert p.xq.state(p.repo)['t']['merged'] == p.base
    assert wt.exists() is (failure != 'final-receipt')
    out = capsys.readouterr().out
    assert ('worktree kept: ' if wt.exists() else 'worktree removed ') in out
    if failure == 'remove':
        row, = p.receipt()['worktrees']
        assert row['decision'] == 'error'
        assert 'git worktree remove refused' in out


@pytest.mark.parametrize('outcome', ['success', 'failure', 'timeout', 'still-kept', 'absent', 'open', 'idle'])
def test_merge_salvage_contract(p, outcome, capsys):
    wt = p.wt('with space')
    p.task(wt, status='verified')
    leftover = wt / 'ignored'
    leftover.mkdir()
    (leftover / 'scratch').write_text('preserve me')
    salvage = [sys.executable, '-c',
               'import pathlib,sys; p=pathlib.Path(sys.argv[1]); '
               '(pathlib.Path.cwd() / "salvaged").write_text((p / "ignored/scratch").read_text()); '
               '(p / "ignored/scratch").unlink()']
    keep = [sys.executable, '-c',
            'import pathlib,sys; raise SystemExit(int((pathlib.Path(sys.argv[1]) / "ignored/scratch").exists()))']
    settings = dict(keep_if_command=keep)
    if outcome != 'absent':
        settings['salvage_command'] = salvage
    p.configure(prune=settings)
    if outcome == 'open':
        p.task(wt, status='verified', tid='other')
    calls = []
    real_run = p.xq.run

    def run(argv, **kwargs):
        if argv[:len(salvage)] == salvage:
            calls.append(argv)
            assert kwargs['cwd'] == p.repo
            assert 0 < kwargs['timeout'] <= 300
            assert not kwargs.get('shell')
            if outcome in ('failure', 'timeout'):
                return SimpleNamespace(returncode=124 if outcome == 'timeout' else 1,
                                       stdout='', stderr='timeout' if outcome == 'timeout' else 'failed')
            if outcome == 'still-kept':
                return SimpleNamespace(returncode=0, stdout='', stderr='')
        return real_run(argv, **kwargs)

    p.monkeypatch.setattr(p.xq.module_of('run'), 'run', run)
    if outcome == 'idle':
        assert p.cli('prune', '--execute') == 0
    else:
        assert p.cli('merge', '--id', 't', '--commit', p.base) == 0
        assert p.xq.state(p.repo)['t']['merged'] == p.base
    assert bool(calls) is (outcome not in ('absent', 'open', 'idle'))
    assert wt.exists() is (outcome != 'success')
    if outcome == 'success':
        assert (p.repo / 'salvaged').read_text() == 'preserve me'
        row, = p.receipt()['worktrees']
        assert row['salvage']['command'] == salvage
        assert row['decision'] == 'removed'
    if outcome in ('failure', 'timeout'):
        assert 'salvage_command' in capsys.readouterr().out
        assert p.receipt()['worktrees'][0]['salvage']['returncode'] in (1, 124)


def test_hook_warns_per_merged_worktree_without_blocking(p, capsys):
    import io
    for tid in ('one', 'two'):
        p.task(p.wt(tid), tid=tid)
    missing = p.wt('missing')
    p.task(missing, tid='missing')
    p.git('worktree', 'remove', str(missing))
    p.monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    assert p.cli('hook') == 0
    lines = [line for line in capsys.readouterr().err.splitlines() if 'merged task' in line]
    assert len(lines) == 2
    assert all('WARN' in line for line in lines)
    assert any('one' in line for line in lines)
    assert any('two' in line for line in lines)


@pytest.mark.parametrize('command', [None, [], 1, ['']])
def test_invalid_salvage_config(p, command):
    p.configure(prune=dict(salvage_command=command))
    with pytest.raises(SystemExit, match='prune'):
        p.cli('prune')
