"""Worktree creation uses real temporary repositories, without host configuration or executors."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import load_xq


@pytest.fixture
def w(tmp_path, monkeypatch, isolated_queue_environment):
    repo = (tmp_path / 'repo').resolve()
    repo.mkdir()
    monkeypatch.chdir(repo)
    xq = load_xq()

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull,
                               *args], cwd=cwd or repo, capture_output=True, text=True,
                              check=True).stdout.strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    for name in ('src/app.py', 'src/nested/old.py', 'tests/test_app.py', 'docs/guide.md',
                 'media/large.bin', 'space dir/file.txt', 'README.md'):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('fixture\n', encoding='utf-8')
    (repo / '.gitignore').write_text('.agents/\n', encoding='utf-8')
    git('add', '.')
    git('commit', '-qm', 'base')
    base = git('rev-parse', 'HEAD')
    (repo / '.agents/briefs').mkdir(parents=True)
    brief = repo / '.agents/briefs/task.md'
    settings = {}

    def configure(**extra):
        settings.update(extra)
        (repo / '.agents/config.json').write_text(json.dumps(settings), encoding='utf-8')

    def write_brief(files='`tests/test_app.py`'):
        brief.write_text('Result: implement task\n\n## Acceptance\nFiles: ' + files +
                         '\nChecks: pytest\nNotes: notes.md\n', encoding='utf-8')

    def cli(*args):
        monkeypatch.setattr(sys, 'argv', ['xq', 'worktree', '--id', 'task', '--brief', str(brief), *args])
        return xq.main()

    wt = tmp_path / 'repo-worktrees/task'
    write_brief()
    return SimpleNamespace(**locals())


def test_sparse_base_plus_files_directories_are_deduplicated(w, capsys):
    w.configure(worktree={'sparse_base': ['src', 'src/', 'not-at-base']})
    w.write_brief('`tests/test_app.py`, `docs/guide.md`, `src/app.py`, README.md and prose')
    assert w.cli() == 0
    assert w.git('sparse-checkout', 'list', cwd=w.wt).splitlines() == ['docs', 'src', 'tests']
    assert (w.wt / 'src/app.py').is_file()
    assert (w.wt / 'docs/guide.md').is_file()
    assert not (w.wt / 'media').exists()
    assert w.git('branch', '--show-current', cwd=w.wt) == 'codex/task'
    assert w.git('rev-parse', 'HEAD', cwd=w.wt) == w.base
    out = capsys.readouterr().out
    assert str(w.wt) in out and all(name in out for name in ('docs', 'src', 'tests'))
    assert w.git('status', '--porcelain', cwd=w.wt) == ''


def test_new_file_uses_nearest_existing_parent_at_base(w):
    w.configure(worktree={'sparse_base': []})
    w.write_brief('`src/nested/new/deeper/file.py`, `new-top/file.py`, `notes.md`')
    # Disk-only directories do not count as existing at the selected base.
    (w.repo / 'src/nested/new/deeper').mkdir(parents=True)
    assert w.cli() == 0
    assert w.git('sparse-checkout', 'list', cwd=w.wt) == 'src/nested'
    assert (w.wt / 'src/nested/old.py').is_file()
    assert (w.wt / 'README.md').is_file()
    assert not (w.wt / 'media').exists()


def test_only_backticked_files_tokens_and_glob_directory_prefixes_count(w):
    w.configure(worktree={'sparse_base': []})
    w.write_brief('`src/nested/*.py`, `space dir/file.txt`; docs/guide.md and media/** are prose')
    with w.brief.open('a', encoding='utf-8') as stream:
        stream.write('\n```md\nFiles: `media/large.bin`\n```\n')
    assert w.cli() == 0
    assert w.git('sparse-checkout', 'list', cwd=w.wt).splitlines() == ['space dir', 'src/nested']
    assert not (w.wt / 'docs').exists()
    assert not (w.wt / 'media').exists()


@pytest.mark.parametrize('options,settings', [(['--full'], {'sparse_base': ['src']}), ([], {}),
                                             ([], {'sparse_base': None})])
def test_full_override_and_unconfigured_sparse_base(w, capsys, options, settings):
    w.configure(worktree=settings)
    assert w.cli(*options) == 0
    assert (w.wt / 'media/large.bin').is_file()
    assert w.git('config', '--default', 'false', '--get', 'core.sparseCheckout', cwd=w.wt) == 'false'
    assert 'full checkout' in capsys.readouterr().out


def test_no_worktree_configuration_defaults_to_full(w):
    assert w.cli() == 0
    assert (w.wt / 'media/large.bin').is_file()


def test_existing_path_refused_without_creating_branch(w, capsys):
    w.wt.mkdir(parents=True)
    sentinel = w.wt / 'keep'
    sentinel.write_text('keep', encoding='utf-8')
    with pytest.raises(SystemExit) as exc:
        w.cli()
    assert 'already exists' in str(exc.value)
    assert sentinel.read_text(encoding='utf-8') == 'keep'
    assert 'codex/task' not in w.git('branch', '--list')


def test_existing_branch_refused_without_creating_path(w, capsys):
    w.git('branch', 'codex/task')
    with pytest.raises(SystemExit) as exc:
        w.cli()
    assert 'already exists' in str(exc.value)
    assert not w.wt.exists()
    assert w.git('rev-parse', 'codex/task') == w.base


def test_verify_scan_does_not_report_sparse_files_as_deleted(w):
    w.configure(worktree={'sparse_base': ['src']})
    assert w.cli() == 0
    scan = w.xq.worktree_scan(w.repo, {'id': 'task', 'worktree': str(w.wt)}, context='verify')
    assert scan['modified'] == []
    assert scan['hidden'] == []
    assert scan['untracked'] == []
    assert 'media/large.bin' in scan['sparse']


def sparse_scan_worktree(w):
    # Sort exclusions before the real changes so an early status cap would lose them.
    excluded = w.repo / 'aaa-excluded'
    excluded.mkdir()
    for number in range(12):
        (excluded / '{}.txt'.format(number)).write_text('excluded\n', encoding='utf-8')
    w.git('add', 'aaa-excluded')
    w.git('commit', '-qm', 'many exclusions')
    w.configure(worktree={'sparse_base': ['src']})
    assert w.cli() == 0
    return {line[2:] for line in w.git('ls-files', '-v', cwd=w.wt).splitlines()
            if line.startswith('S ')}


def small_scan_limit(w, monkeypatch, limit):
    monkeypatch.setattr(w.xq.module_of('WORKTREE_SCAN_LIMIT'), 'WORKTREE_SCAN_LIMIT', limit)
    # The original status helper captures the constant in its default argument.
    status = w.xq.worktree_status
    monkeypatch.setattr(status, '__defaults__', (limit,) + status.__defaults__[1:])


def test_sparse_scan_exclusions_do_not_consume_limit(w, monkeypatch, capsys):
    excluded = sparse_scan_worktree(w)
    limit = 4
    assert len(excluded) > limit
    small_scan_limit(w, monkeypatch, limit)
    (w.wt / 'src/app.py').write_text('modified\n', encoding='utf-8')
    (w.wt / 'src/nested/old.py').unlink()
    (w.wt / 'src/staged.py').write_text('staged\n', encoding='utf-8')
    w.git('add', 'src/staged.py', cwd=w.wt)
    (w.wt / 'aaa-excluded').mkdir()
    (w.wt / 'aaa-excluded/untracked.txt').write_text('untracked\n', encoding='utf-8')
    task = {'id': 'task', 'worktree': str(w.wt)}
    capsys.readouterr()

    scan = w.xq.worktree_scan(w.repo, task, context='verify')
    assert set(scan['modified']) == {'src/app.py', 'src/nested/old.py', 'src/staged.py'}
    assert scan['untracked'] == ['aaa-excluded/untracked.txt']
    assert scan['hidden'] == []
    assert set(scan['sparse']) == excluded
    assert scan['truncated'] is False
    w.xq.worktree_sensitive(w.repo, task, scan, None)
    assert 'status listing stopped' not in capsys.readouterr().err


def test_full_scan_over_limit_still_reports_truncation(w, monkeypatch, capsys):
    assert w.cli('--full') == 0
    small_scan_limit(w, monkeypatch, 2)
    (w.wt / 'src/app.py').write_text('modified\n', encoding='utf-8')
    (w.wt / 'src/nested/old.py').unlink()
    (w.wt / 'untracked.txt').write_text('untracked\n', encoding='utf-8')
    task = {'id': 'task', 'worktree': str(w.wt)}
    capsys.readouterr()

    scan = w.xq.worktree_scan(w.repo, task, context='verify')
    assert len(scan['modified']) + len(scan['hidden']) + len(scan['untracked']) == 2
    assert scan['truncated'] is True
    w.xq.worktree_sensitive(w.repo, task, scan, None)
    assert 'status listing stopped after 2 entries' in capsys.readouterr().err


def test_sparse_scan_keeps_present_skip_worktree_and_assume_unchanged_paths(w, monkeypatch):
    excluded = sparse_scan_worktree(w)
    small_scan_limit(w, monkeypatch, 3)
    (w.wt / 'media').mkdir()
    (w.wt / 'media/large.bin').write_text('materialized edit\n', encoding='utf-8')
    w.git('update-index', '--assume-unchanged', 'src/app.py', 'src/nested/old.py', cwd=w.wt)
    w.git('-c', 'core.sparseCheckout=false', 'update-index', '--skip-worktree', 'media/large.bin', cwd=w.wt)
    (w.wt / 'src/app.py').write_text('hidden edit\n', encoding='utf-8')
    (w.wt / 'src/nested/old.py').unlink()

    scan = w.xq.worktree_scan(w.repo, {'id': 'task', 'worktree': str(w.wt)}, context='verify')
    assert set(scan['hidden']) == {'media/large.bin', 'src/app.py', 'src/nested/old.py'}
    assert set(scan['sparse']) == excluded - {'media/large.bin'}
    assert scan['modified'] == []
    assert scan['truncated'] is False


def test_configured_location_branch_prefix_and_main(w):
    w.git('checkout', '-qb', 'develop')
    (w.repo / 'README.md').write_text('develop', encoding='utf-8')
    w.git('commit', '-qam', 'develop')
    develop = w.git('rev-parse', 'HEAD')
    w.git('checkout', '-q', 'main')
    w.configure(main='develop', worktree={'dir': '../custom trees', 'branch_prefix': 'tasks/',
                                        'sparse_base': ['docs']})
    assert w.cli() == 0
    path = w.tmp_path / 'custom trees/task'
    assert path.is_dir()
    assert w.git('branch', '--show-current', cwd=path) == 'tasks/task'
    assert w.git('rev-parse', 'HEAD', cwd=path) == develop


def test_explicit_base_uses_its_tree_not_the_current_checkout(w):
    w.git('checkout', '-qb', 'other')
    (w.repo / 'only-other').mkdir()
    (w.repo / 'only-other/file.py').write_text('other', encoding='utf-8')
    w.git('add', '.')
    w.git('commit', '-qm', 'other tree')
    w.configure(main='other', worktree={'sparse_base': ['only-other', 'src']})
    w.write_brief('`only-other/new.py`, `tests/test_app.py`')
    assert w.cli('--base', 'main') == 0
    assert w.git('rev-parse', 'HEAD', cwd=w.wt) == w.base
    assert w.git('sparse-checkout', 'list', cwd=w.wt).splitlines() == ['src', 'tests']


@pytest.mark.parametrize('value', ['../src', '/tmp/src', 'src/../../outside'])
def test_invalid_sparse_paths_refused_before_creation(w, value):
    w.configure(worktree={'sparse_base': [value]})
    with pytest.raises(SystemExit) as exc:
        w.cli()
    assert 'xq:' in str(exc.value)
    assert not w.wt.exists()


@pytest.mark.parametrize('settings', [[], {'dir': ''}, {'branch_prefix': 1}, {'sparse_base': 'src'}])
def test_invalid_worktree_config_refused(w, settings):
    w.configure(worktree=settings)
    with pytest.raises(SystemExit) as exc:
        w.cli()
    assert 'invalid .agents/config.json' in str(exc.value)
    assert not w.wt.exists()


@pytest.mark.parametrize('args', [('--id', '../escape'), ('--base', '--bad-ref')])
def test_invalid_id_or_base_refused_before_creation(w, args):
    with pytest.raises(SystemExit):
        w.cli(*args)
    assert not w.wt.exists()


def test_empty_sparse_selection_keeps_only_root_files(w):
    w.configure(worktree={'sparse_base': []})
    w.write_brief('`new-top/file.py`, `notes.md`, `*.md`')
    assert w.cli() == 0
    assert w.git('sparse-checkout', 'list', cwd=w.wt) == ''
    assert (w.wt / 'README.md').is_file()
    assert not (w.wt / 'media').exists()


def test_full_checkout_from_a_sparse_primary(w):
    w.git('sparse-checkout', 'set', '--cone', 'src')
    assert not (w.repo / 'media').exists()
    assert w.cli('--full') == 0
    assert (w.wt / 'media/large.bin').is_file()
    assert not (w.repo / 'media').exists()


def test_partial_failure_preserves_worktree_and_branch(w, monkeypatch, capsys):
    w.configure(worktree={'sparse_base': ['src']})
    original = w.xq.worktree_git

    def broken(checkout, *args, **kwargs):
        if args[0] == 'sparse-checkout':
            raise SystemExit('injected sparse-checkout failure')
        return original(checkout, *args, **kwargs)

    monkeypatch.setattr(w.xq.module_of('worktree_git'), 'worktree_git', broken)
    with pytest.raises(SystemExit, match='injected'):
        w.cli()
    assert w.wt.is_dir()
    assert w.git('rev-parse', 'codex/task') == w.base
    assert 'preserved path' in capsys.readouterr().err


@pytest.mark.parametrize('files', ['`/tmp/outside/file.py`', '`src/../outside.py`', '`.git/config`'])
def test_unsafe_brief_paths_refused_before_creation(w, files):
    w.configure(worktree={'sparse_base': []})
    w.write_brief(files)
    with pytest.raises(SystemExit, match='repository-relative'):
        w.cli()
    assert not w.wt.exists()
