"""launch: worktree, preflight, compose, start and assign in one step; the Codex companion is a fake node on PATH."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import load_xq

FAKE_NODE = '''import json, os, sys
with open(os.environ['FAKE_NODE_LOG'], 'a') as log:
    log.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(),
                          'plugin_data': os.environ.get('CLAUDE_PLUGIN_DATA')}) + '\\n')
mode = os.environ.get('FAKE_NODE_MODE', 'ok')
if mode == 'fail':
    sys.stderr.write('codex: not logged in\\n')
    sys.exit(1)
print(json.dumps({'jobId': 'task-abc-123', 'status': 'queued'}) if mode == 'ok' else 'started in the background')
'''


@pytest.fixture
def L(tmp_path, monkeypatch, isolated_queue_environment):
    home = isolated_queue_environment
    repo = (tmp_path / 'repo').resolve()
    repo.mkdir()
    monkeypatch.chdir(repo)
    xq = load_xq()
    monkeypatch.setattr(xq.module_of('resource_readings'), 'resource_readings', lambda root: dict(
        load=0, cpus=2, repo_free_gb=10, temp_free_gb=10))
    counts = dict(codex=0, agy=0)
    monkeypatch.setattr(xq.module_of('live_process_counts'), 'live_process_counts', lambda samples=None: counts)

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull, *args],
                              cwd=cwd or repo, capture_output=True, text=True, check=True).stdout.strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    (repo / 'AGENTS.md').write_text('Project rules.\n', encoding='utf-8')
    (repo / 'src').mkdir()
    (repo / 'src/app.py').write_text('x = 1\n', encoding='utf-8')
    (repo / '.gitignore').write_text('.agents/ledger*\n.agents/review/\n', encoding='utf-8')
    (repo / '.agents/briefs').mkdir(parents=True)
    brief = '.agents/briefs/task.md'
    (repo / brief).write_text('# Task\n\nResult: `src/app.py` sets x to 2.\n\n## Acceptance\n\nFiles: `src/app.py`\n'
                              'Checks: `python3 -c "import src.app"`\nNotes: task-notes.md\n', encoding='utf-8')
    (repo / '.agents/config.json').write_text(json.dumps({'context_files': ['AGENTS.md']}), encoding='utf-8')
    git('add', '.')
    git('commit', '-qm', 'base')
    companion = home / 'codex/scripts/codex-companion.mjs'
    companion.parent.mkdir(parents=True)
    companion.write_text('', encoding='utf-8')
    monkeypatch.setattr(xq.module_of('plugin_binary'), 'plugin_binary', lambda kind, *a, **k: str(companion))
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    node = bin_dir / 'node'
    node.write_text('#!' + sys.executable + '\n' + FAKE_NODE, encoding='utf-8')
    node.chmod(0o755)
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + os.environ['PATH'])
    log = tmp_path / 'node.jsonl'
    monkeypatch.setenv('FAKE_NODE_LOG', str(log))
    wt = (tmp_path / 'repo-worktrees/task').resolve()

    def cli(*args):
        monkeypatch.setattr(sys, 'argv', ['xq', *args])
        return xq.main()

    def launch(*args, tid='task'):
        return cli('launch', '--id', tid, '--brief', brief, *args)

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return SimpleNamespace(**locals())


def test_launch_creates_worktree_composes_starts_and_records(L, capsys):
    assert L.launch('--effort', 'high', '--model', 'gpt-x') == 0
    out = capsys.readouterr().out
    assert 'launched task: codex job task-abc-123 in ' + str(L.wt) in out
    assert L.git('branch', '--show-current', cwd=L.wt) == 'codex/task'
    prompt = L.repo / '.agents/review/task.prompt.md'
    assert 'Project rules.' in prompt.read_text() and 'sets x to 2' in prompt.read_text()
    [call] = L.calls()
    assert call['cwd'] == str(L.wt)
    assert call['argv'] == [str(L.companion), 'task', '--background', '--json', '--write', '--cwd', str(L.wt),
                            '--effort', 'high', '--model', 'gpt-x', '--prompt-file', str(prompt)]
    task = L.xq.state(L.repo)['task']
    assert (task['status'], task['job'], task['effort'], task['model']) == ('running', 'task-abc-123', 'high', 'gpt-x')
    assert task['worktree'] == str(L.wt)
    [event] = [e for e in L.xq.events(L.repo) if e.get('event') == 'assign']
    assert event['prompt'] == str(prompt) and event['prompt_sha256']


def test_dry_run_creates_starts_and_records_nothing(L, capsys):
    assert L.launch('--dry-run') == 0
    out = capsys.readouterr().out
    assert 'would create worktree: ' + str(L.wt) in out
    assert "would run: node " in out and '--prompt-file ' + str(L.repo / '.agents/review/task.prompt.md') in out
    assert 'nothing created, started or recorded' in out
    assert not L.wt.exists() and not (L.repo / '.agents/review').exists()
    assert L.calls() == [] and L.xq.state(L.repo) == {}


def test_uncertain_launch_records_nothing_and_names_the_reconcile_step(L, monkeypatch):
    for mode in ('fail', 'text'):
        monkeypatch.setenv('FAKE_NODE_MODE', mode)
        tid = 'task-' + mode
        with pytest.raises(SystemExit) as exc:
            L.launch(tid=tid)
        assert 'Codex launch uncertain' in str(exc.value) and 'status --cwd' in str(exc.value)
        assert ('not logged in' in str(exc.value)) == (mode == 'fail')
        assert tid not in L.xq.state(L.repo)


def test_preflight_refusal_starts_nothing_and_keeps_the_new_worktree(L, capsys):
    L.counts['codex'] = 5
    with pytest.raises(SystemExit) as exc:
        L.launch()
    assert 'launch refused by preflight' in str(exc.value) and '--worktree' in str(exc.value)
    assert L.wt.is_dir() and L.calls() == [] and L.xq.state(L.repo) == {}
    L.counts['codex'] = 0
    assert L.launch('--worktree', str(L.wt)) == 0
    assert L.xq.state(L.repo)['task']['worktree'] == str(L.wt)


def test_running_id_is_refused_before_anything_is_created(L):
    assert L.launch() == 0
    with pytest.raises(SystemExit) as exc:
        L.launch('--worktree', str(L.wt))
    assert 'already running' in str(exc.value)
    assert len(L.calls()) == 1


def test_launch_promotes_a_queued_task(L):
    assert L.cli('assign', '--id', 'task', '--executor', 'codex', '--brief', L.brief, '--queued') == 0
    assert L.xq.state(L.repo)['task']['status'] == 'queued'
    assert L.launch() == 0
    assert L.xq.state(L.repo)['task']['status'] == 'running'


def test_plugin_data_default_is_passed_and_recorded(L, monkeypatch):
    data = L.home / '.claude/plugins/data/codex-openai-codex'
    data.mkdir(parents=True)
    assert L.launch() == 0
    assert L.calls()[0]['plugin_data'] == str(data)
    [event] = [e for e in L.xq.events(L.repo) if e.get('event') == 'assign']
    assert event['codex_state_root'] == str(data.resolve())


def test_failed_record_after_launch_prints_the_assign_command(L, monkeypatch):
    def refuse(a):
        raise SystemExit('xq: ledger busy')
    monkeypatch.setattr(L.xq.module_of('cmd_launch'), 'record_assign', refuse)
    with pytest.raises(SystemExit) as exc:
        L.launch()
    message = str(exc.value)
    assert 'job task-abc-123 is running' in message and 'xq.py assign --id task --executor codex' in message
    assert '--job task-abc-123 --worktree ' + str(L.wt) in message


def test_executor_that_xq_does_not_launch_is_refused(L):
    with pytest.raises(SystemExit):
        L.cli('launch', '--id', 'task', '--brief', L.brief, '--executor', 'agy')
