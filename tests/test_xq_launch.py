"""launch: worktree, preflight, compose, start and assign in one step; the Codex companion is a fake node on PATH."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import load_xq

FAKE_BRIDGE = '''import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_BRIDGE_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
repo = args[args.index('--repo') + 1]
queue = os.path.join(repo, '.agy-bridge', 'queue')
if args[:2] == ['queue', 'add']:
    job = json.load(open(args[2]))
    print('would send: ' + ', '.join(job['files']))
    if '--dry-run' not in args:
        os.makedirs(queue, exist_ok=True)
        open(os.path.join(queue, job['name'] + '.job'), 'w').write(json.dumps(job))
elif args[:2] == ['queue', 'run']:
    print('ran')
'''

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
    bridge = home / 'agy-bridge'
    bridge.write_text('#!' + sys.executable + '\n' + FAKE_BRIDGE, encoding='utf-8')
    bridge.chmod(0o755)
    monkeypatch.setattr(xq.module_of('plugin_binary'), 'plugin_binary',
                        lambda kind, *a, **k: str({'codex': companion, 'agy': bridge}[kind]))
    agy_brief = '.agents/briefs/review.md'
    (repo / agy_brief).write_text('# Review\n\nResult: a list of defects in `src/app.py`.\n\n## Acceptance\n\n'
                                  'Files: none\nChecks: the lead reproduces each claim\nNotes: none\n', encoding='utf-8')
    job = tmp_path / 'review.json'
    job.write_text(json.dumps({'name': 'review', 'task': 'Review src/app.py.', 'files': ['src/app.py'],
                               'timeout': '15m'}), encoding='utf-8')
    monkeypatch.setenv('FAKE_BRIDGE_LOG', str(tmp_path / 'bridge.jsonl'))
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


def test_executor_that_xq_does_not_launch_is_not_offered(L):
    with pytest.raises(SystemExit):
        L.cli('launch', '--id', 'task', '--brief', L.brief, '--executor', 'cloud')


def bridge_calls(L):
    log = L.tmp_path / 'bridge.jsonl'
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def agy(L, *extra, tid='review'):
    return L.cli('launch', '--executor', 'agy', '--id', tid, '--brief', L.agy_brief, '--job-file', str(L.job), *extra)


def wait_for(path, seconds=10):
    import time
    deadline = time.time() + seconds
    while time.time() < deadline and not (path.exists() and path.read_text()):
        time.sleep(0.05)
    return path.read_text() if path.exists() else ''


def test_agy_launch_validates_queues_promotes_and_runs_detached(L, capsys):
    assert agy(L) == 0
    out = capsys.readouterr().out
    assert 'launched review: agy run by queue run pid' in out and 'poll --id review --wait' in out
    log = L.repo / '.agy-bridge/queue/launch-review.log'
    assert 'ran' in wait_for(log)
    root = str(L.repo)
    assert bridge_calls(L) == [['queue', 'add', str(L.job), '--repo', root, '--dry-run'],
                               ['queue', 'add', str(L.job), '--repo', root], ['queue', 'run', '--repo', root]]
    events = [e for e in L.xq.events(L.repo) if e.get('event') == 'assign']
    assert [e['queued'] for e in events] == [True, False]
    task = L.xq.state(L.repo)['review']
    assert task['status'] == 'running' and 'effort' not in task


def test_agy_dry_run_shows_the_files_and_records_nothing(L, capsys):
    assert agy(L, '--dry-run') == 0
    out = capsys.readouterr().out
    assert 'would send: src/app.py' in out and 'would run (detached): ' in out
    assert bridge_calls(L) == [['queue', 'add', str(L.job), '--repo', str(L.repo), '--dry-run']]
    assert L.xq.state(L.repo) == {} and not (L.repo / '.agy-bridge/queue/review.job').exists()


def test_agy_refuses_other_pending_jobs_before_recording(L):
    queue = L.repo / '.agy-bridge/queue'
    queue.mkdir(parents=True)
    (queue / 'someone-else.job').write_text('{}')
    with pytest.raises(SystemExit) as exc:
        agy(L)
    assert 'someone-else' in str(exc.value) and 'nothing was recorded or added' in str(exc.value)
    assert L.xq.state(L.repo) == {} and not (queue / 'review.job').exists()
    assert agy(L, '--no-run') == 0
    assert L.xq.state(L.repo)['review']['status'] == 'running'
    assert ['queue', 'run', '--repo', str(L.repo)] not in bridge_calls(L)


def test_agy_preflight_refusal_leaves_it_queued_and_a_rerun_does_not_add_twice(L, capsys):
    L.counts['agy'] = 1
    with pytest.raises(SystemExit) as exc:
        agy(L)
    assert 'stays queued' in str(exc.value)
    assert L.xq.state(L.repo)['review']['status'] == 'queued'
    L.counts['agy'] = 0
    assert agy(L) == 0
    assert 'the same job is already pending' in capsys.readouterr().out
    adds = [c for c in bridge_calls(L) if c[:2] == ['queue', 'add'] and '--dry-run' not in c]
    assert len(adds) == 1
    wait_for(L.repo / '.agy-bridge/queue/launch-review.log')


def test_agy_with_active_watcher_promotes_before_adding_and_starts_no_run(L, monkeypatch, capsys):
    for name in ('agy_runner_active',):
        for module in (L.xq.module_of('agy_stage'), L.xq.module_of('AgyAdapter'), L.xq.module_of(name)):
            monkeypatch.setattr(module, name, lambda root: True, raising=False)
    assert agy(L) == 0
    assert 'run by the active bridge watcher' in capsys.readouterr().out
    assert [e['queued'] for e in L.xq.events(L.repo) if e.get('event') == 'assign'] == [False]
    assert ['queue', 'run', '--repo', str(L.repo)] not in bridge_calls(L)


def test_agy_job_name_must_equal_the_id(L):
    with pytest.raises(SystemExit) as exc:
        agy(L, tid='other')
    assert "name 'review'" in str(exc.value)
    assert bridge_calls(L) == [] and L.xq.state(L.repo) == {}


def test_codex_only_options_are_refused_for_agy(L):
    with pytest.raises(SystemExit) as exc:
        agy(L, '--effort', 'high')
    assert 'apply only to an executor with a worktree' in str(exc.value)


def test_launch_writes_only_in_the_repository_and_beside_it(L):
    for out in (str(L.tmp_path / 'elsewhere.prompt.md'), '.agents/review/task.txt', '../x.prompt.md'):
        with pytest.raises(SystemExit) as exc:
            L.launch('--out', out)
        assert '--out must be a *.prompt.md path inside the repository' in str(exc.value)
    for directory in (str(L.home / '.config'), '.agents/wt', '..', '../other-worktrees'):
        (L.repo / '.agents/config.json').write_text(json.dumps({'worktree': {'dir': directory}}), encoding='utf-8')
        with pytest.raises(SystemExit) as exc:
            L.launch()
        assert 'worktree.dir must place task worktrees beside the repository' in str(exc.value)
    assert L.calls() == [] and L.xq.state(L.repo) == {}
    (L.repo / '.agents/config.json').write_text(json.dumps({'worktree': {'dir': '../repo-wt'}}), encoding='utf-8')
    assert L.launch() == 0 and L.xq.state(L.repo)['task']['worktree'] == str((L.tmp_path / 'repo-wt/task').resolve())


def test_agy_reuses_an_identical_pending_job_and_explains_a_different_one(L, capsys):
    queue = L.repo / '.agy-bridge/queue'
    queue.mkdir(parents=True)
    (queue / 'review.job').write_text(json.dumps({'name': 'review', 'task': 'Something else.', 'files': ['src/app.py']}))
    with pytest.raises(SystemExit) as exc:
        agy(L)
    message = str(exc.value)
    assert 'already has a different pending job' in message and 'queue cancel review' in message
    assert 'review-r2' in message and bridge_calls(L) == [] and L.xq.state(L.repo) == {}
    (queue / 'review.job').unlink()
    # The manual recipe: a queued assign, then queue add by hand; launch then finds the same job pending.
    assert L.cli('assign', '--id', 'review', '--executor', 'agy', '--brief', L.agy_brief, '--queued') == 0
    (queue / 'review.job').write_text(L.job.read_text())
    assert agy(L) == 0
    assert 'the same job is already pending' in capsys.readouterr().out
    assert not any(c[:2] == ['queue', 'add'] for c in bridge_calls(L))
    wait_for(L.repo / '.agy-bridge/queue/launch-review.log')
