"""launch --executor agy --implement, poll of implementation jobs and the agy model preflight; agy-bridge and agy are
fake scripts on disk (no real job, no provider call)."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import load_xq

JOB = 'a' * 32

FAKE_BRIDGE = '''import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_BRIDGE_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if args[:2] == ['queue', 'add']:
    print('would send: src/app.py')
elif args[:1] == ['implement']:
    if os.environ.get('FAKE_IMPLEMENT_EXIT'):
        sys.stderr.write('agy-bridge: refused by R5\\n')
        sys.exit(int(os.environ['FAKE_IMPLEMENT_EXIT']))
    if '--dry-run' in args[:args.index('--')]:
        print(json.dumps({'manifest': [], 'write_dirs': [], 'check_configured': False}))
    else:
        print(json.dumps({'job_id': os.environ['FAKE_JOB_ID'], 'phase': 'queued'}))
elif args[:2] == ['jobs', 'show']:
    path = os.environ['FAKE_JOB_STATE']
    if not os.path.exists(path):
        sys.stderr.write('agy-bridge: no implementation job\\n')
        sys.exit(2)
    print(open(path).read())
'''

FAKE_AGY = '''import os, sys
assert sys.argv[1:] == ['models']
with open(os.environ['FAKE_AGY_LOG'], 'a') as log:
    log.write(os.getcwd() + '\\n')
if os.environ.get('FAKE_AGY_EXIT'):
    sys.stderr.write('not signed in\\n')
    sys.exit(int(os.environ['FAKE_AGY_EXIT']))
print('Fetching available models...')
print('model-a-high\\tModel A (High)')
print('model-a-low\\tModel A (Low)')
'''


def write_script(path, body):
    path.write_text('#!' + sys.executable + '\n' + body, encoding='utf-8')
    path.chmod(0o755)


@pytest.fixture
def L(tmp_path, monkeypatch, isolated_queue_environment):
    home = isolated_queue_environment
    repo = (tmp_path / 'repo').resolve()
    repo.mkdir()
    monkeypatch.chdir(repo)
    xq = load_xq()
    monkeypatch.setattr(xq.module_of('resource_readings'), 'resource_readings', lambda root: dict(
        load=0, cpus=2, repo_free_gb=10, temp_free_gb=10))
    monkeypatch.setattr(xq.module_of('live_process_counts'), 'live_process_counts',
                        lambda samples=None: dict(codex=0, agy=0))

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull, *args],
                              cwd=cwd or repo, capture_output=True, text=True, check=True).stdout.strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    (repo / 'src/lib').mkdir(parents=True)
    (repo / 'src/app.py').write_text('x = 1\n', encoding='utf-8')
    (repo / 'src/lib/util.py').write_text('y = 1\n', encoding='utf-8')
    (repo / 'tests').mkdir()
    (repo / 'tests/test_app.py').write_text('def test_x(): pass\n', encoding='utf-8')
    (repo / '.gitignore').write_text('.agents/ledger*\n.agents/review/\n.agy-bridge/\n', encoding='utf-8')
    (repo / '.agents/briefs').mkdir(parents=True)
    brief = '.agents/briefs/task.md'
    (repo / brief).write_text('# Task\n\nResult: `src/app.py` sets x to 2.\n\n## Acceptance\n\n'
                              'Files: `src/app.py`, `tests/test_new.py`\nChecks: `python3 -m pytest -q tests`\n'
                              'Notes: task-notes.md\n', encoding='utf-8')
    git('add', '.')
    git('commit', '-qm', 'base')
    bridge = home / 'agy-bridge'
    write_script(bridge, FAKE_BRIDGE)
    monkeypatch.setattr(xq.module_of('plugin_binary'), 'plugin_binary', lambda kind, *a, **k: str(bridge))
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    write_script(bin_dir / 'agy', FAKE_AGY)
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + os.environ['PATH'])
    state = tmp_path / 'job.json'
    for name, value in (('FAKE_BRIDGE_LOG', tmp_path / 'bridge.jsonl'), ('FAKE_AGY_LOG', tmp_path / 'agy.log'),
                        ('FAKE_JOB_STATE', state), ('FAKE_JOB_ID', JOB)):
        monkeypatch.setenv(name, str(value))

    def cli(*args):
        monkeypatch.setattr(sys, 'argv', ['xq', *args])
        return xq.main()

    def launch(*args, tid='task'):
        return cli('launch', '--executor', 'agy', '--implement', '--id', tid, '--brief', brief, *args)

    def calls():
        log = tmp_path / 'bridge.jsonl'
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def agy_runs():
        log = tmp_path / 'agy.log'
        return log.read_text().splitlines() if log.exists() else []

    def phase(name, **extra):
        state.write_text(json.dumps(dict(job_id=JOB, phase=name, **extra)), encoding='utf-8')

    def configure(**agy):
        (repo / '.agents/config.json').write_text(json.dumps({'agy': agy}), encoding='utf-8')

    return SimpleNamespace(**locals())


def options(call):
    """The bridge argv before the task text, and the task text."""
    cut = call.index('--')
    return call[:cut], ' '.join(call[cut + 1:])


# --- Files: -> bridge inputs --------------------------------------------------------------------------------------

def test_files_map_to_inputs_and_write_dirs(L):
    inputs = L.xq.implement_inputs
    assert inputs(L.repo, ['src/app.py']) == (['--file', 'src/app.py'], [], [])
    # A new file makes its folder a write dir; the sent file's folder then is one too.
    assert inputs(L.repo, ['src/app.py', 'tests/test_new.py']) == (['--file', 'src/app.py'], ['src', 'tests'], [])
    assert inputs(L.repo, ['src/**/*.py', 'src/lib/util.py']) == (
        ['--glob', 'src/**/*.py', '--file', 'src/lib/util.py'], ['src'], [])
    assert inputs(L.repo, ['src/lib/']) == (['--glob', 'src/lib/**'], ['src/lib'], [])
    args, dirs, warnings = inputs(L.repo, ['NEW.md', 'src/app.py'])
    assert dirs == ['.'] and 'whole repository' in warnings[0]


@pytest.mark.parametrize('item', ['*.py', '/etc/hosts', '../other/x.py', '~/x'])
def test_unscoped_or_outside_files_are_refused(L, item):
    with pytest.raises(SystemExit):
        L.xq.implement_inputs(L.repo, [item])


def test_brief_without_files_is_refused_before_the_bridge(L, capsys):
    (L.repo / L.brief).write_text('# T\n\nResult: x.\n\n## Acceptance\n\nFiles: none\nChecks: none\nNotes: none\n')
    with pytest.raises(SystemExit) as exc:
        L.launch('--dry-run')
    assert 'Files:' in str(exc.value) and L.calls() == []


# --- launch --------------------------------------------------------------------------------------------------------

def test_dry_run_runs_the_bridge_dry_run_and_records_nothing(L, capsys):
    assert L.launch('--dry-run') == 0
    out = capsys.readouterr().out
    [call] = L.calls()
    argv, task = options(call)
    assert argv == ['implement', '-C', str(L.repo), '--file', 'src/app.py', '--write-dir', 'src',
                    '--write-dir', 'tests', '--dry-run']
    assert 'sets x to 2' in task and '## Acceptance' in task
    assert 'would run: ' in out and '--dry-run' not in out.split('would run: ')[1]
    assert 'nothing started or recorded' in out and L.xq.state(L.repo) == {}


def test_launch_starts_the_job_and_records_its_id(L, capsys):
    L.configure(model='model-a-high', profile='/opt/agy-profile')
    assert L.launch() == 0
    assert 'launched task: agy implement job ' + JOB in capsys.readouterr().out
    dry, start = L.calls()
    assert '--dry-run' in options(dry)[0] and '--dry-run' not in options(start)[0]
    assert options(start)[0][-4:] == ['--model', 'model-a-high', '--profile', '/opt/agy-profile']
    task = L.xq.state(L.repo)['task']
    assert (task['status'], task['executor'], task['job'], task['implement']) == ('running', 'agy', JOB, True)
    assert L.agy_runs() and Path(L.agy_runs()[0]) != L.repo  # agy models ran outside the repository


def test_launch_with_worktree_snapshots_it_and_records_it(L):
    wt = (L.tmp_path / 'repo-worktrees/task').resolve()
    L.git('worktree', 'add', '-q', '-b', 'xq/task', str(wt))
    assert L.launch('--worktree', str(wt)) == 0
    assert all(options(call)[0][1:3] == ['-C', str(wt)] for call in L.calls())
    assert L.xq.state(L.repo)['task']['worktree'] == str(wt)


def test_bridge_refusal_starts_and_records_nothing(L, monkeypatch):
    monkeypatch.setenv('FAKE_IMPLEMENT_EXIT', '3')
    with pytest.raises(SystemExit) as exc:
        L.launch()
    assert 'implement --dry-run refused' in str(exc.value)
    assert len(L.calls()) == 1 and L.xq.state(L.repo) == {}


def test_unreadable_start_answer_is_an_uncertain_launch(L, monkeypatch):
    monkeypatch.setenv('FAKE_JOB_ID', 'not-a-job')
    with pytest.raises(SystemExit) as exc:
        L.launch()
    assert 'launch uncertain' in str(exc.value) and 'jobs list' in str(exc.value)
    assert L.xq.state(L.repo) == {}


def test_options_that_do_not_apply_are_refused(L, tmp_path):
    with pytest.raises(SystemExit):
        L.launch('--job-file', str(tmp_path / 'job.json'))
    with pytest.raises(SystemExit):
        L.launch('--effort', 'high')
    with pytest.raises(SystemExit) as exc:
        L.cli('launch', '--executor', 'codex', '--implement', '--id', 'task', '--brief', L.brief)
    assert '--implement applies only to --executor agy' in str(exc.value)
    assert L.calls() == []


# --- poll ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('phase,status', [
    ('ready', 'done'), ('verified', 'done'), ('checks_failed', 'failed'), ('no_changes', 'failed'),
    ('timed_out', 'failed'), ('failed', 'failed')])
def test_poll_records_the_finish_of_a_final_phase(L, capsys, phase, status):
    assert L.launch() == 0
    L.phase(phase, bridge_exit=0 if status == 'done' else 4, check_exit=0 if phase == 'verified' else None,
            patch_sha256='b' * 64, detail='check output tail' if status == 'failed' else None)
    assert L.cli('poll', '--executor', 'agy') == 0
    task = L.xq.state(L.repo)['task']
    assert (task['status'], task['agy_phase']) == (status, phase)
    assert task['observation']['state'] == status
    if status == 'done':
        assert task['patch_sha256'] == 'b' * 64 and 'jobs apply ' + JOB + ' --sha256 ' + 'b' * 64 in task['summary']
    else:
        assert phase in task['summary'] and 'check output tail' in task['summary']
    assert ['jobs', 'show', JOB] in L.calls()


def test_poll_leaves_running_and_interrupted_jobs_open(L, capsys):
    assert L.launch() == 0
    L.phase('checking')
    assert L.cli('poll', '--id', 'task') == 0
    assert L.xq.state(L.repo)['task']['status'] == 'running'
    assert L.xq.state(L.repo)['task']['observation']['state'] == 'running'
    L.phase('interrupted')
    assert L.cli('poll', '--executor', 'agy') == 0
    task = L.xq.state(L.repo)['task']
    assert task['status'] == 'running' and task['observation']['state'] == 'unknown'
    assert 'jobs resume ' + JOB in capsys.readouterr().out


def test_poll_reports_an_unreadable_job_as_a_problem(L, capsys):
    assert L.launch() == 0
    assert L.cli('poll', '--executor', 'agy') == 1
    assert 'PROBLEM task' in capsys.readouterr().out
    assert L.xq.state(L.repo)['task']['status'] == 'running'


def test_poll_wait_ends_at_the_finish(L):
    assert L.launch() == 0
    L.phase('verified', check_exit=0, patch_sha256='c' * 64, bridge_exit=0)
    assert L.cli('poll', '--id', 'task', '--wait', '--timeout', '30s', '--interval', '5s') == 0
    assert L.xq.state(L.repo)['task']['status'] == 'done'


# --- model preflight -----------------------------------------------------------------------------------------------

def test_listed_model_names_are_parsed_from_agy_models_output(L):
    text = 'Fetching available models...\nmodel-a-high\tModel A (High)\nmodel-b\tModel B\n\nsingle-name\n'
    assert L.xq.listed_agy_models(text) == ['model-a-high', 'model-b', 'single-name']


def test_preflight_without_a_model_runs_nothing(L, capsys):
    assert L.cli('preflight', '--executor', 'agy') == 0
    assert 'agy default (no model configured; not checked)' in capsys.readouterr().out and L.agy_runs() == []


def test_preflight_accepts_a_listed_model_and_refuses_another(L, capsys):
    L.configure(model='model-a-low')
    assert L.cli('preflight', '--executor', 'agy') == 0
    assert 'agy model model-a-low: listed by agy models' in capsys.readouterr().out
    L.configure(model='model-z-removed')
    assert L.cli('preflight', '--executor', 'agy') == 1
    out = capsys.readouterr().out
    assert 'agy preflight refused' in out and 'model-z-removed is not listed by agy models' in out
    assert L.cli('preflight', '--executor', 'agy', '--model', 'model-a-high') == 0


def test_preflight_falls_back_to_the_config_allow_list(L, monkeypatch, capsys):
    monkeypatch.setenv('FAKE_AGY_EXIT', '1')
    L.configure(model='model-a-high')
    assert L.cli('preflight', '--executor', 'agy') == 1
    assert 'cannot check agy model model-a-high' in capsys.readouterr().out
    L.configure(model='model-a-high', models=['model-a-high'])
    assert L.cli('preflight', '--executor', 'agy') == 0
    assert 'against agy.models' in capsys.readouterr().out
    L.configure(model='model-z', models=['model-a-high'])
    assert L.cli('preflight', '--executor', 'agy') == 1


def test_unlisted_model_refuses_the_launch_before_the_job_starts(L):
    L.configure(model='model-z-removed')
    with pytest.raises(SystemExit) as exc:
        L.launch()
    assert 'refused by preflight' in str(exc.value)
    assert [call for call in L.calls() if '--dry-run' not in options(call)[0]] == []
    assert L.xq.state(L.repo) == {}


def test_queue_job_model_is_checked_before_queue_add(L, tmp_path):
    (L.repo / '.agents/briefs/review.md').write_text(
        '# Review\n\nResult: defects in `src/app.py`.\n\n## Acceptance\n\nFiles: none\nChecks: lead\nNotes: none\n')
    job = tmp_path / 'review.json'
    job.write_text(json.dumps({'name': 'review', 'task': 'Review.', 'files': ['src/app.py'], 'model': 'model-z'}))
    with pytest.raises(SystemExit) as exc:
        L.cli('launch', '--executor', 'agy', '--id', 'review', '--brief', '.agents/briefs/review.md',
              '--job-file', str(job))
    assert 'model-z is not listed by agy models' in str(exc.value) and 'nothing was recorded or added' in str(exc.value)
    assert [call[:2] for call in L.calls()] == [['queue', 'add']] and '--dry-run' in L.calls()[0]
    assert L.xq.state(L.repo) == {}
