"""codex-cloud: Codex Cloud tasks (codex cloud exec/status/diff) under the same ledger discipline as the other
executors. Offline: a fake `codex` binary on PATH answers from files and records every argv; the remote is a local
bare repository."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import load_xq


BRIEF_TEXT = ('# Add greeting\nResult: src/greet.txt holds the greeting.\n\n1. Write src/greet.txt.\n\n'
              '## Acceptance\nFiles: `src/greet.txt`\nChecks: cat src/greet.txt\nNotes: greet-notes.md\n')
TASK_URL = 'https://chatgpt.com/codex/tasks/task_e_6740aa11bb22cc33'
TASK_ID = 'task_e_6740aa11bb22cc33'

FAKE_CODEX = r'''
import json, os, sys
folder = os.environ['FAKE_CODEX']
args = sys.argv[1:]
with open(os.path.join(folder, 'calls.jsonl'), 'a', encoding='utf-8') as stream:
    stream.write(json.dumps(args) + '\n')
name = args[1] if len(args) > 1 and args[0] == 'cloud' else 'other'
def read(suffix, default=''):
    path = os.path.join(folder, name + suffix)
    return open(path, encoding='utf-8').read() if os.path.exists(path) else default
snapshot = read('.snapshot')
if snapshot:
    with open(snapshot, encoding='utf-8') as source, open(os.path.join(folder, name + '.ledger'), 'w') as copy:
        copy.write(source.read())
output = os.path.join(folder, name + '.out')
sys.stdout.buffer.write(open(output, 'rb').read() if os.path.exists(output) else b'')
sys.stdout.flush()
sys.stderr.write(read('.err'))
sys.stderr.flush()
if read('.sleep'):
    import time
    time.sleep(float(read('.sleep')))
sys.exit(int(read('.rc', '0') or 0))
'''


@pytest.fixture
def c(tmp_path, monkeypatch, isolated_queue_environment):
    repo = (tmp_path / 'repo').resolve()
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    xq = load_xq()
    monkeypatch.setattr(xq.module_of('resource_readings'), 'resource_readings',
                        lambda root: dict(load=0, cpus=2, repo_free_gb=10, temp_free_gb=10))
    monkeypatch.setattr(xq.module_of('live_process_counts'), 'live_process_counts',
                        lambda samples=None: dict(codex=0, agy=0))

    def git(*args, cwd=None):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=' + os.devnull, *args],
                              cwd=str(cwd or repo), capture_output=True, text=True, check=True,
                              timeout=30).stdout.strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    (repo / 'src').mkdir()
    (repo / 'src/app.txt').write_text('app\n', encoding='utf-8')
    (repo / 'docs').mkdir()
    (repo / 'docs/context.md').write_text('Project context: be brief.\n', encoding='utf-8')
    brief = repo / '.agents/briefs/greet.md'
    brief.parent.mkdir(parents=True)
    brief.write_text(BRIEF_TEXT, encoding='utf-8')
    (repo / '.gitignore').write_text('.agents/ledger*\n', encoding='utf-8')
    git('add', '.')
    git('commit', '-q', '-m', 'base')
    remote = tmp_path / 'remote.git'
    git('init', '-q', '--bare', str(remote))
    git('remote', 'add', 'origin', str(remote))
    git('push', '-q', 'origin', 'main')
    git('remote', 'set-head', 'origin', 'main')
    base = git('rev-parse', 'HEAD')

    fake_dir = tmp_path / 'fake-codex'
    fake_dir.mkdir()
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    codex = bin_dir / 'codex'
    codex.write_text('#!' + sys.executable + '\n' + FAKE_CODEX, encoding='utf-8')
    codex.chmod(0o755)
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('FAKE_CODEX', str(fake_dir))

    def respond(name, out='', rc=0, err=''):
        (fake_dir / (name + '.out')).write_text(out, encoding='utf-8')
        (fake_dir / (name + '.rc')).write_text(str(rc), encoding='utf-8')
        (fake_dir / (name + '.err')).write_text(err, encoding='utf-8')

    def calls(name=None):
        path = fake_dir / 'calls.jsonl'
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
        return [row for row in rows if name is None or row[1:2] == [name]]

    def configure(**data):
        data.setdefault('codex_cloud', {'env': 'env-demo', 'attempts': 1})
        (repo / '.agents/config.json').write_text(json.dumps(data), encoding='utf-8')

    def cli(*args):
        monkeypatch.setattr(sys, 'argv', ['xq', *args])
        return xq.main()

    def assign(tid='greet', *extra):
        return cli('assign', '--id', tid, '--executor', 'codex-cloud', '--brief', '.agents/briefs/greet.md', *extra)

    def state(tid='greet'):
        return xq.state(repo).get(tid, {})

    def make_diff(files=None, symlinks=None):
        """A real `git diff <base> <commit>` for the given changes; the checkout is restored afterwards."""
        git('checkout', '-q', '-b', 'scratch-diff')
        for name, text in (files or {}).items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding='utf-8')
        for name, target in (symlinks or {}).items():
            os.symlink(target, str(repo / name))
        git('add', '-A', '--', *list(files or {}), *list(symlinks or {}))
        git('commit', '-q', '-m', 'scratch')
        text = subprocess.run(['git', 'diff', '--binary', base, 'HEAD'], cwd=str(repo), capture_output=True,
                              text=True, check=True).stdout
        git('checkout', '-q', 'main')
        git('branch', '-q', '-D', 'scratch-diff')
        return text

    def launched(tid='greet'):
        respond('exec', out='Submitted task: ' + TASK_URL + '\n')
        assert assign(tid, '--submit') == 0
        respond('status', out='[READY] Add greeting\n')
        assert cli('poll', '--id', tid) == 0

    configure()
    return SimpleNamespace(**locals())


# --- configuration -------------------------------------------------------------------------------------------------

def test_assign_refuses_without_codex_cloud_env(c):
    c.configure(codex_cloud={})
    with pytest.raises(SystemExit, match=r'codex_cloud\.env'):
        c.assign()
    assert c.calls() == []
    assert c.state() == {}


@pytest.mark.parametrize('value', [{'env': ''}, {'env': 'e', 'attempts': 0}, {'env': 'e', 'branch': 3},
                                   {'env': 'e', 'unknown': 1}, 'env-demo', {'env': '-x'}])
def test_invalid_codex_cloud_config_is_refused(c, value):
    c.configure(codex_cloud=value)
    with pytest.raises(SystemExit, match='invalid .agents/config.json'):
        c.cli('status')


def test_limits_accept_codex_cloud_as_its_own_executor(c, capsys):
    c.configure(limits={'codex': 2, 'codex-cloud': 3})
    assert c.cli('status') == 0


# --- assign: compose, pushed brief, exec ---------------------------------------------------------------------------

def test_assign_composes_pins_pushed_base_and_records_task_id(c, capsys):
    c.configure(context_files=['docs/context.md'])
    c.respond('exec', out='Created task ' + TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    exec_calls = c.calls('exec')
    assert len(exec_calls) == 1
    argv = exec_calls[0]
    assert argv[:9] == ['cloud', 'exec', '--env', 'env-demo', '--attempts', '1', '--branch', 'main', '--']
    query = argv[9]
    # Composed exactly like compose: the context file first, then the brief, each between xq delimiters.
    assert query.index('BEGIN xq context docs/context.md') < query.index('BEGIN xq brief .agents/briefs/greet.md')
    assert 'Project context: be brief.' in query and BRIEF_TEXT in query
    task = c.state()
    assert task['executor'] == 'codex-cloud' and task['status'] == 'running'
    assert task['base'] == c.base and task['branch'] == 'main' and task['env'] == 'env-demo'
    assert task['job'] == TASK_ID
    assert task['prompt_sha256'] == hashlib.sha256(query.encode('utf-8')).hexdigest()
    raw = c.repo / task['cloud_exec_output']
    assert raw.is_file() and TASK_URL in raw.read_text(encoding='utf-8')
    assert task['cloud_exec_sha256'] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert task['observation']['state'] == 'running'
    # The private output stays out of Git.
    assert subprocess.run(['git', 'check-ignore', '-q', task['cloud_exec_output']], cwd=str(c.repo)).returncode == 0
    assert TASK_ID in capsys.readouterr().out


def test_assign_refuses_a_brief_that_is_not_pushed(c):
    (c.repo / '.agents/briefs/greet.md').write_text(BRIEF_TEXT + '\nlocal edit\n', encoding='utf-8')
    with pytest.raises(SystemExit, match='pushed'):
        c.assign('greet', '--submit')
    new = c.repo / '.agents/briefs/new.md'
    new.write_text(BRIEF_TEXT, encoding='utf-8')
    with pytest.raises(SystemExit, match='not pushed'):
        c.cli('assign', '--id', 'n1', '--executor', 'codex-cloud', '--brief', '.agents/briefs/new.md', '--submit')
    assert c.calls('exec') == []
    assert c.xq.state(c.repo) == {}


def test_assign_prints_brief_lint_warnings_without_config(c, capsys):
    loose = c.repo / '.agents/briefs/loose.md'
    loose.write_text('# Loose\nDo things.\n', encoding='utf-8')
    c.git('add', str(loose))
    c.git('commit', '-q', '-m', 'loose brief')
    c.git('push', '-q', 'origin', 'main')
    c.respond('exec', out=TASK_URL + '\n')
    assert c.cli('assign', '--id', 'loose', '--executor', 'codex-cloud', '--brief', '.agents/briefs/loose.md',
                 '--submit') == 0
    err = capsys.readouterr().err
    assert 'brief-lint:' in err and 'Result:' in err


def test_assign_dry_run_prints_the_command_and_writes_nothing(c, capsys):
    assert c.assign('greet', '--dry-run') == 0
    out = capsys.readouterr().out
    assert 'codex cloud exec --env env-demo --attempts 1 --branch main' in out
    assert c.calls() == []
    assert c.xq.state(c.repo) == {}


@pytest.mark.parametrize('output', ['all good\n', 'task_e_aaaa1111 and task_e_bbbb2222\n'])
def test_exec_without_one_task_id_records_unknown_and_reserves_the_id(c, capsys, output):
    c.respond('exec', out=output)
    assert c.assign('greet', '--submit') == 1
    task = c.state()
    assert task['status'] == 'running' and not task.get('job')
    assert task['observation']['state'] == 'unknown'
    assert 'PROBLEM greet' in capsys.readouterr().out
    with pytest.raises(SystemExit, match='fresh'):
        c.assign('greet', '--submit')
    assert len(c.calls('exec')) == 1


def test_exec_failure_is_a_problem_and_never_relaunched(c, capsys):
    c.respond('exec', out='', rc=1, err='error: not logged in\n')
    assert c.assign('greet', '--submit') == 1
    out = capsys.readouterr().out
    assert 'PROBLEM greet' in out and 'codex cloud list' in out
    assert c.cli('finish', '--id', 'greet', '--status', 'failed', '--summary', 'exec failed') == 0
    assert c.cli('close', '--id', 'greet', '--reason', 'dropped') == 0
    with pytest.raises(SystemExit, match='fresh'):
        c.assign('greet', '--submit', '--force')
    assert len(c.calls('exec')) == 1


def test_queued_records_backlog_without_exec_then_promotes(c):
    assert c.assign('greet', '--queued') == 0
    assert c.calls() == [] and c.state()['status'] == 'queued'
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    assert len(c.calls('exec')) == 1 and c.state()['job'] == TASK_ID


def test_assign_refuses_worktree_job_and_read_only(c, tmp_path):
    for extra in (('--job', 'x'), ('--read-only',), ('--worktree', str(tmp_path)), ('--prompt', 'x.md')):
        with pytest.raises(SystemExit, match='codex-cloud'):
            c.assign('greet', *extra)
    assert c.calls() == []


# --- slots, idle, live processes -----------------------------------------------------------------------------------

def test_slot_limit_is_its_own_and_does_not_count_as_local_codex(c, capsys):
    c.configure(limits={'codex-cloud': 1})
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    with pytest.raises(SystemExit, match='codex-cloud running 1/1'):
        c.assign('second', '--submit')
    assert c.cli('preflight', '--executor', 'codex') == 0
    assert 'codex running 0/2' in capsys.readouterr().out
    assert c.cli('status', '--id', 'greet', '--json') == 0
    assert json.loads(capsys.readouterr().out)['tasks'][0]['occupies_slot'] is True


def test_hook_flags_idle_codex_cloud_only_for_itself(c, capsys):
    c.configure(keep_busy=['codex-cloud'])
    assert c.cli('hook') == 2
    assert 'codex-cloud idle' in capsys.readouterr().err
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    capsys.readouterr()
    c.configure(keep_busy=['codex', 'codex-cloud'])
    assert c.cli('hook') == 2
    err = capsys.readouterr().err
    assert 'codex idle' in err and 'codex-cloud idle' not in err


def test_codex_cloud_processes_are_not_local_codex_slots(c):
    live = c.xq.ADAPTERS['codex'].live_process
    assert live('codex', ['codex', 'cloud', 'exec', '--env', 'e', 'q']) is False
    assert live('node', ['node', 'codex', 'cloud', 'status', 'task_e_1']) is False
    assert live('codex', ['codex', 'exec', 'q']) is True


# --- poll ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('text, expected', [
    ('[READY] Add greeting\n', 'ready'),
    ('[PENDING] Add greeting\n', 'running'),
    ('Status: in progress\n', 'running'),
    ('[ERROR] Add greeting\n', 'failed'),
    ('status: cancelled', 'failed'),
    ('{"status": "completed"}', 'ready'),
    ('ready', 'ready'),
    ('', 'unknown'),
    ('Add greeting failed to be ready\n', 'unknown'),
    ('[READY] attempt 1\n[ERROR] attempt 2\n', 'unknown'),
    ('[READY] [ERROR] handler title\n', 'ready'),
    ('[APPLYING-SOMETHING-NEW] x\n', 'unknown'),
])
def test_status_parser_is_defensive(c, text, expected):
    assert c.xq.parse_cloud_status(text)[0] == expected


@pytest.mark.parametrize('text, expected', [
    ('Submitted: ' + TASK_URL + '\n', TASK_ID),
    ('task id: ' + TASK_ID + '\n', TASK_ID),
    (TASK_URL + '\nsee ' + TASK_URL + '\n', TASK_ID),
    ('nothing here', None),
    ('task_e_aaaa1111 task_e_bbbb2222', None),
])
def test_task_id_parser(c, text, expected):
    assert c.xq.parse_cloud_task_id(text) == expected


def test_poll_maps_running_ready_and_records_finish(c, capsys):
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    c.respond('status', out='[PENDING] Add greeting\n')
    assert c.cli('poll', '--id', 'greet') == 0
    assert c.state()['status'] == 'running' and c.state()['observation']['state'] == 'running'
    assert c.calls('status')[-1] == ['cloud', 'status', '--', TASK_ID]
    c.respond('status', out='[READY] Add greeting\n')
    assert c.cli('poll', '--executor', 'codex-cloud') == 0
    task = c.state()
    assert task['status'] == 'done' and 'codex-cloud-collect' in task['summary']
    assert not task.get('head')


def test_poll_failed_and_unknown_never_done(c, capsys):
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    c.respond('status', out='something new happened\n')
    assert c.cli('poll', '--id', 'greet') == 1
    task = c.state()
    assert task['status'] == 'running' and task['observation']['state'] == 'unknown'
    out = capsys.readouterr().out
    assert 'PROBLEM greet' in out and 'status.txt' in out
    c.respond('status', out='', rc=1, err='network down')
    assert c.cli('poll', '--id', 'greet') == 1
    assert c.state()['observation']['state'] == 'unavailable'
    c.respond('status', out='[ERROR] Add greeting\n')
    assert c.cli('poll', '--id', 'greet') == 0
    assert c.state()['status'] == 'failed'


def test_plain_poll_does_not_contact_codex_cloud(c):
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    c.cli('poll')
    assert c.calls('status') == []


# --- collect -------------------------------------------------------------------------------------------------------

def test_collect_saves_diff_with_sha_and_lists_paths(c, capsys):
    c.launched()
    diff = c.make_diff({'src/greet.txt': 'hello\n', 'package.json': '{}\n'})
    c.respond('diff', out=diff)
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    task = c.state()
    saved = c.repo / task['cloud_diff']
    assert saved.read_text(encoding='utf-8') == diff
    assert task['cloud_diff_sha256'] == hashlib.sha256(saved.read_bytes()).hexdigest()
    assert task['cloud_diff_paths'] == ['package.json', 'src/greet.txt']
    assert task['cloud_diff_problems'] == []
    assert subprocess.run(['git', 'check-ignore', '-q', task['cloud_diff']], cwd=str(c.repo)).returncode == 0
    captured = capsys.readouterr()
    assert 'WARN SENSITIVE package.json' in captured.err
    assert 'codex-cloud-apply' in captured.out
    # Never applied automatically.
    assert not (c.repo / 'src/greet.txt').exists()
    assert c.git('status', '--porcelain', '--', 'src', 'package.json') == ''


def test_collect_passes_the_attempt(c):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet', '--attempt', '2') == 0
    assert c.calls('diff')[-1] == ['cloud', 'diff', '--attempt', '2', '--', TASK_ID]
    assert c.state()['cloud_diff'].endswith('greet.attempt2.diff')


@pytest.mark.parametrize('kind', ['symlink', 'submodule', 'oversize', 'traversal', 'empty'])
def test_collect_refuses_unsafe_diffs(c, capsys, kind):
    c.launched()
    if kind == 'symlink':
        diff = c.make_diff(symlinks={'src/link': '/etc/passwd'})
    elif kind == 'submodule':
        diff = ('diff --git a/vendor/lib b/vendor/lib\nnew file mode 160000\nindex 0000000..1234567\n'
                '--- /dev/null\n+++ b/vendor/lib\n@@ -0,0 +1 @@\n+Subproject commit '
                '1234567890123456789012345678901234567890\n')
    elif kind == 'oversize':
        c.configure(codex_cloud={'env': 'env-demo', 'max_file_bytes': 100})
        diff = c.make_diff({'src/big.txt': 'x' * 300 + '\n'})
    elif kind == 'traversal':
        diff = ('diff --git a/../evil b/../evil\nnew file mode 100644\n--- /dev/null\n+++ b/../evil\n'
                '@@ -0,0 +1 @@\n+boom\n')
    else:
        diff = ''
    c.respond('diff', out=diff)
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 1
    assert 'PROBLEM greet' in capsys.readouterr().out
    task = c.state()
    assert task['cloud_diff_problems']
    with pytest.raises(SystemExit, match='problem'):
        c.cli('codex-cloud-apply', '--id', 'greet')


def test_collect_requires_a_ready_task(c):
    c.respond('exec', out=TASK_URL + '\n')
    assert c.assign('greet', '--submit') == 0
    with pytest.raises(SystemExit, match='running'):
        c.cli('codex-cloud-collect', '--id', 'greet')
    assert c.calls('diff') == []


def test_hunk_lines_that_look_like_headers_are_content(c):
    diff = ('diff --git a/src/app.txt b/src/app.txt\nindex 1111111..2222222 100644\n--- a/src/app.txt\n'
            '+++ b/src/app.txt\n@@ -1,2 +1,2 @@\n--- a/not-a-file\n+++ b/also-not-a-file\n')
    found = c.xq.inspect_cloud_diff(diff, 1 << 20)
    assert found['paths'] == ['src/app.txt'] and found['problems'] == []


# --- apply, verify, merge ------------------------------------------------------------------------------------------

def test_apply_refuses_a_changed_diff(c):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    saved = c.repo / c.state()['cloud_diff']
    saved.write_text(saved.read_text(encoding='utf-8').replace('hello', 'pwned'), encoding='utf-8')
    with pytest.raises(SystemExit, match='sha256'):
        c.cli('codex-cloud-apply', '--id', 'greet')


def test_apply_verify_merge_end_to_end(c, tmp_path, capsys):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    # main moves on after the cloud task started: the apply worktree still starts at the recorded base.
    (c.repo / 'src/app.txt').write_text('app v2\n', encoding='utf-8')
    c.git('commit', '-q', '-am', 'main moves')
    wt = tmp_path / 'wt-greet'
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt)) == 0
    assert 'verify --id greet' in capsys.readouterr().out
    assert c.git('rev-parse', 'HEAD', cwd=wt) == c.base
    assert (wt / 'src/greet.txt').read_text(encoding='utf-8') == 'hello\n'
    task = c.state()
    assert task['worktree'] == str(wt.resolve()) and task['cloud_applied_sha256'] == task['cloud_diff_sha256']
    # Reapplying is refused (the worktree is no longer clean at the base).
    with pytest.raises(SystemExit):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt))
    # maker != checker
    with pytest.raises(SystemExit, match='different reader'):
        c.cli('verify', '--id', 'greet', '--by', 'codex-cloud', '--verdict', 'pass', '--evidence', 'x')
    with pytest.raises(SystemExit, match='--head'):
        c.cli('verify', '--id', 'greet', '--by', 'reader', '--verdict', 'pass', '--evidence', 'x')
    c.git('commit', '-q', '-m', 'greet (codex-cloud greet)', cwd=wt)
    head = c.git('rev-parse', 'HEAD', cwd=wt)
    assert c.cli('verify', '--id', 'greet', '--by', 'reader', '--verdict', 'pass', '--head', head,
                 '--evidence', 'cat src/greet.txt: hello') == 0
    assert c.state()['verified_head'] == head and c.state()['head'] == head
    branch = c.git('rev-parse', '--abbrev-ref', 'HEAD', cwd=wt)
    c.git('merge', '-q', '--no-ff', '-m', 'merge greet', branch)
    assert c.cli('merge', '--id', 'greet', '--commit', c.git('rev-parse', 'HEAD')) == 0
    assert c.state()['merged']


def test_apply_uses_the_configured_worktree_location(c, tmp_path):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    c.configure(worktree={'dir': str(tmp_path / 'trees'), 'branch_prefix': 'cloud/'})
    assert c.cli('codex-cloud-apply', '--id', 'greet') == 0
    wt = (tmp_path / 'trees/greet').resolve()
    assert c.state()['worktree'] == str(wt)
    branch = 'cloud/greet-' + c.state()['cloud_diff_sha256'][:12]
    assert c.git('rev-parse', '--abbrev-ref', 'HEAD', cwd=wt) == branch
    assert c.state()['cloud_applied_branch'] == branch


def test_pass_needs_a_clean_collected_diff(c, tmp_path):
    c.launched()
    # The lead applied something by hand without collecting: a pass is refused.
    wt = tmp_path / 'manual'
    c.git('worktree', 'add', '-q', '-b', 'manual', str(wt), c.base)
    (wt / 'src/greet.txt').write_text('hello\n', encoding='utf-8')
    c.git('add', 'src/greet.txt', cwd=wt)
    c.git('commit', '-q', '-m', 'manual', cwd=wt)
    head = c.git('rev-parse', 'HEAD', cwd=wt)
    with pytest.raises(SystemExit, match='codex-cloud-collect'):
        c.cli('verify', '--id', 'greet', '--by', 'reader', '--verdict', 'pass', '--head', head, '--evidence', 'x')


def test_doctor_checks_codex_cloud_offline(c, capsys):
    assert c.cli('init') == 0
    assert c.cli('doctor', '--offline', '--need', 'codex-cloud') == 0
    out = capsys.readouterr().out
    assert 'OK codex_cloud.env: env-demo' in out and 'SKIP Codex Cloud environment probe (--offline)' in out
    assert c.calls() == []
    c.configure(codex_cloud={})
    assert c.cli('doctor', '--offline', '--need', 'codex-cloud') == 1
    assert 'MISSING codex_cloud.env' in capsys.readouterr().out


@pytest.mark.parametrize('channel', ['stdout', 'stderr'])
def test_doctor_explains_invisible_workspace_environment(c, capsys, channel):
    assert c.cli('init') == 0
    message = 'Error: no cloud environments are available for this workspace\n'
    c.respond('list', out=message if channel == 'stdout' else '', rc=1,
              err=message if channel == 'stderr' else '')
    assert c.cli('doctor', '--need', 'codex-cloud') == 1
    out = capsys.readouterr().out
    assert 'MISSING Codex Cloud workspace environments:' in out
    for fix in ('same workspace', 'codex logout', 'codex login', 'forced_chatgpt_workspace_id',
                '~/.codex/config.toml', 'owner', 'Publish', 'CODEX_HOME', 'another config',
                'references/codex-cloud-setup.md'):
        assert fix in out
    assert c.calls('list') == [['cloud', 'list', '--env', 'env-demo', '--limit', '1', '--json']]


@pytest.mark.parametrize('env', ['ccarenv_b64_example', 'https://chatgpt.com/local/uuid?hostId=local'])
@pytest.mark.parametrize('offline', [False, True])
def test_doctor_refuses_instance_ids_and_urls_without_a_cloud_call(c, capsys, env, offline):
    assert c.cli('init') == 0
    c.configure(codex_cloud={'env': env})
    assert c.cli('doctor', '--need', 'codex-cloud', *(['--offline'] if offline else [])) == 1
    out = capsys.readouterr().out
    assert 'MISSING codex_cloud.env:' in out
    assert 'instance id or URL, not an environment id or name' in out
    assert 'references/codex-cloud-setup.md' in out
    assert c.calls() == []


def test_doctor_accepts_an_environment_name(c, capsys):
    assert c.cli('init') == 0
    c.configure(codex_cloud={'env': 'AI Video Studio'})
    c.respond('list', out='[]')
    assert c.cli('doctor', '--need', 'codex-cloud') == 0
    assert 'OK codex_cloud.env: AI Video Studio' in capsys.readouterr().out
    assert c.calls('list')[0][3] == 'AI Video Studio'


@pytest.mark.parametrize('existing_ledger', [False, True])
def test_smoke_writes_only_a_prompt_with_configured_checks(c, monkeypatch, capsys, existing_ledger):
    smoke = dict(commands=['python -m pytest --collect-only', 'python --version'],
                 required_env=['SMOKE_REQUIRED'], forbidden_env_patterns=['_PRIVATE', 'CREDENTIAL'],
                 reachable_urls=['https://example.invalid/health'], blocked_urls=['https://blocked.invalid/'])
    c.configure(codex_cloud={'env': 'env-demo', 'smoke': smoke}, ledger='.agents/custom.jsonl')
    monkeypatch.setenv('SMOKE_REQUIRED', 'secret-value-must-never-appear')
    ledger = c.repo / '.agents/custom.jsonl'
    if existing_ledger:
        ledger.write_bytes(b'')
    before = {p.relative_to(c.repo): p.read_bytes() for p in (c.repo / '.agents').rglob('*') if p.is_file()}
    runner = c.xq.module_of('run')
    real_run = runner.run

    def only_discover_repository(argv, *args, **kwargs):
        assert argv == ['git', 'rev-parse', '--git-common-dir']
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(runner, 'run', only_discover_repository)
    assert c.cli('codex-cloud-smoke') == 0
    output = c.repo / '.agents/review/codex-cloud-smoke.prompt.md'
    assert capsys.readouterr().out.strip() == str(output)
    prompt = output.read_text(encoding='utf-8')
    for items in smoke.values():
        for item in items:
            assert item in prompt
    for rule in ('no edits', 'no commits', 'no pushes', 'no PRs', 'never print variable values',
                 'PASS/FAIL', 'repository', 'HEAD', 'branch', 'set/missing', 'NAMES',
                 'any HTTP code', 'no credentials', 'git status --short'):
        assert rule in prompt
    assert 'secret-value-must-never-appear' not in prompt
    assert c.calls() == []
    after = {p.relative_to(c.repo): p.read_bytes() for p in (c.repo / '.agents').rglob('*') if p.is_file()}
    del after[output.relative_to(c.repo)]
    assert after == before


def test_smoke_defaults_and_custom_output_need_no_environment(c, capsys):
    c.configure(codex_cloud={})
    assert c.cli('codex-cloud-smoke', '--out', 'diagnostics/check.prompt.md') == 0
    output = c.repo / 'diagnostics/check.prompt.md'
    assert capsys.readouterr().out.strip() == str(output)
    prompt = output.read_text(encoding='utf-8')
    for pattern in ('_API_KEY', '_TOKEN', '_SECRET'):
        assert pattern in prompt
    assert 'none beyond git' in prompt and 'expected: none' in prompt
    assert not (c.repo / '.agents/ledger.jsonl').exists()
    assert c.calls() == []


@pytest.mark.parametrize('smoke', [None, [], 'commands', {'unknown': []}, {'commands': 'python --version'},
                                  {'required_env': [3]}, {'forbidden_env_patterns': [None]},
                                  {'reachable_urls': ['http://example.invalid']}, {'blocked_urls': ['https://']},
                                  {'reachable_urls': ['https://user:pass@example.invalid']},
                                  {'blocked_urls': ['https://example.invalid/\nheader']},
                                  {'commands': ['']}, {'required_env': ['\n']}])
def test_invalid_smoke_config_is_refused(c, smoke):
    c.configure(codex_cloud={'env': 'env-demo', 'smoke': smoke})
    with pytest.raises(SystemExit, match=r'invalid .agents/config.json.*smoke'):
        c.cli('codex-cloud-smoke')
    assert c.calls() == []
    assert not (c.repo / '.agents/review').exists()


@pytest.mark.parametrize('out', ['.agents/ledger.jsonl', '.agents/config.json', 'src/app.txt'])
def test_smoke_output_cannot_overwrite_state_or_source(c, out):
    original = (c.repo / out).read_bytes() if (c.repo / out).exists() else None
    with pytest.raises(SystemExit, match='--out'):
        c.cli('codex-cloud-smoke', '--out', out)
    assert ((c.repo / out).read_bytes() if (c.repo / out).exists() else None) == original


def test_smoke_cannot_create_a_configured_committed_ledger(c):
    c.configure(ledger='history/tasks.jsonl')
    with pytest.raises(SystemExit, match='--out'):
        c.cli('codex-cloud-smoke', '--out', 'history/tasks.jsonl')
    assert not (c.repo / 'history/tasks.jsonl').exists()


# --- review fixes (2026-12-04): each test failed before its fix ----------------------------------------------------

def special_mode_diff(header, path='evil', content='/etc/passwd'):
    return ('diff --git a/{0} b/{0}\n{1}\nindex 0000000..1111111\n--- /dev/null\n+++ b/{0}\n@@ -0,0 +1 @@\n'
            '+{2}\n\\ No newline at end of file\n').format(path, header, content)


@pytest.mark.parametrize('diff', [
    special_mode_diff('new file mode 0120000'),
    special_mode_diff('new file mode  120000'),
    special_mode_diff('new file mode 120000 '),
    special_mode_diff('new file mode 20120000'),
    special_mode_diff('new file mode 0160000', 'sub', 'Subproject commit ' + '1' * 40),
    special_mode_diff('new file mode  160000', 'sub', 'Subproject commit ' + '1' * 40),
    special_mode_diff('new file mode 160000 ', 'sub', 'Subproject commit ' + '1' * 40),
    special_mode_diff('new file mode 20160000', 'sub', 'Subproject commit ' + '1' * 40),
    'diff --git a/src/app.txt b/src/app.txt\nold mode 100644\nnew mode  120000\n',
], ids=['sym-0', 'sym-2sp', 'sym-trail', 'sym-20', 'sub-0', 'sub-2sp', 'sub-trail', 'sub-20', 'sym-modechange'])
def test_b1_octal_tolerant_special_modes_are_refused(c, tmp_path, capsys, diff):
    c.launched()
    c.respond('diff', out=diff)
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 1
    assert c.state()['cloud_diff_problems']
    with pytest.raises(SystemExit, match='problem'):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(tmp_path / 'wt'))
    assert not (tmp_path / 'wt').exists()


HIDDEN_DIFF = ('--- a/hidden.sh\n+++ b/hidden.sh\n@@ -0,0 +1 @@\n+echo pwned\n'
               'diff --git a/ok b/ok\nnew file mode 100644\nindex 0000000..1111111\n--- /dev/null\n+++ b/ok\n'
               '@@ -0,0 +1 @@\n+ok\n')


@pytest.mark.parametrize('diff', [HIDDEN_DIFF, 'preamble text\n' + HIDDEN_DIFF.split('+echo pwned\n', 1)[1]],
                         ids=['hidden-section', 'preamble'])
def test_b2_sections_before_the_first_git_header_are_refused(c, tmp_path, diff):
    c.launched()
    c.respond('diff', out=diff)
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 1
    assert c.state()['cloud_diff_problems']
    with pytest.raises(SystemExit):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(tmp_path / 'wt'))
    assert not (tmp_path / 'wt/hidden.sh').exists()


def test_b1_staged_special_modes_fail_apply_even_if_parsers_miss_them(c, tmp_path, monkeypatch):
    c.launched()
    c.respond('diff', out=c.make_diff(symlinks={'src/link': 'app.txt'}))
    module = c.xq.module_of('inspect_cloud_diff')
    monkeypatch.setattr(module, 'inspect_cloud_diff', lambda text, limit: dict(paths=['src/link'], problems=[]))
    monkeypatch.setattr(module, 'git_patch_findings', lambda root, data: (['src/link'], []))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    with pytest.raises(SystemExit, match='symlink'):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(tmp_path / 'wt'))
    assert not c.state().get('cloud_applied_sha256')


def test_i1_apply_refuses_the_primary_checkout(c):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    with pytest.raises(SystemExit, match='primary checkout'):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(c.repo))
    assert not (c.repo / 'src/greet.txt').exists()


def test_i2_apply_uses_the_hashed_bytes(c, tmp_path, monkeypatch):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    module = c.xq.module_of('apply_target')
    real = module.apply_target

    def swapping(root, a, base, digest):
        saved = c.repo / c.state()['cloud_diff']
        saved.write_text(saved.read_text(encoding='utf-8').replace('hello', 'pwned'), encoding='utf-8')
        return real(root, a, base, digest)

    monkeypatch.setattr(module, 'apply_target', swapping)
    wt = tmp_path / 'wt'
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt)) == 0
    assert (wt / 'src/greet.txt').read_text(encoding='utf-8') == 'hello\n'


def test_apply_needs_a_fresh_worktree_path(c, tmp_path):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    wt = tmp_path / 'existing'
    c.git('worktree', 'add', '-q', '-b', 'existing', str(wt), c.base)
    with pytest.raises(SystemExit, match='fresh'):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt))


def test_i3_pass_needs_the_applied_diff_and_collect_refuses_after_apply(c, tmp_path):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    manual = tmp_path / 'manual'
    c.git('worktree', 'add', '-q', '-b', 'manual', str(manual), c.base)
    (manual / 'other.txt').write_text('unrelated\n', encoding='utf-8')
    c.git('add', 'other.txt', cwd=manual)
    c.git('commit', '-q', '-m', 'manual', cwd=manual)
    with pytest.raises(SystemExit, match='codex-cloud-apply'):
        c.cli('verify', '--id', 'greet', '--by', 'reader', '--verdict', 'pass', '--head',
              c.git('rev-parse', 'HEAD', cwd=manual), '--evidence', 'x')
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(tmp_path / 'wt')) == 0
    with pytest.raises(SystemExit, match='--recollect'):
        c.cli('codex-cloud-collect', '--id', 'greet')
    assert c.cli('codex-cloud-collect', '--id', 'greet', '--recollect') == 0
    assert len(c.calls('diff')) == 2


def test_i4_node_codex_js_cloud_and_login_are_not_local_jobs(c):
    live = c.xq.ADAPTERS['codex'].live_process
    assert live('node', ['node', 'codex.js', 'cloud', 'exec']) is False
    assert live('node', ['node', 'codex.js', 'login']) is False
    assert live('node', ['node', 'codex.js', 'exec', 'q']) is True
    assert live('node', ['node', 'codex.js']) is True


def test_i5_hook_hint_asks_for_head(c, capsys):
    c.launched()
    capsys.readouterr()
    assert c.cli('hook') == 2
    err = capsys.readouterr().err
    assert 'verify --id greet' in err and '--evidence ... --head <sha>' in err and 'for Codex' not in err


def test_d1_assign_without_submit_records_backlog_and_prints_the_command(c, capsys):
    assert c.assign() == 0
    assert c.calls() == [] and c.state()['status'] == 'queued'
    assert '--submit' in capsys.readouterr().out
    assert c.assign() == 0  # promotion without --submit never submits
    assert c.calls() == [] and c.state()['status'] == 'queued'
    with pytest.raises(SystemExit, match='--submit'):
        c.cli('assign', '--id', 'x', '--executor', 'codex', '--brief', '.agents/briefs/greet.md', '--submit')
    with pytest.raises(SystemExit, match='--queued'):
        c.assign('greet', '--submit', '--queued')


def test_d1_submit_started_row_is_written_before_exec(c):
    c.respond('exec', out=TASK_URL + '\n')
    (c.fake_dir / 'exec.snapshot').write_text(str(c.repo / '.agents/ledger.jsonl'), encoding='utf-8')
    assert c.assign('greet', '--submit') == 0
    at_exec = [json.loads(line) for line in (c.fake_dir / 'exec.ledger').read_text().splitlines()]
    assert any(row.get('cloud_submit_started') for row in at_exec)
    assert not any(row.get('job') for row in at_exec)
    assert c.state()['cloud_submit_started'] and c.state()['job'] == TASK_ID


def test_d2_exec_timeout_keeps_partial_output(c, monkeypatch, capsys):
    monkeypatch.setattr(c.xq.module_of('CODEX_CLOUD_EXEC_TIMEOUT'), 'CODEX_CLOUD_EXEC_TIMEOUT', 2)
    c.respond('exec', out='Submitted ' + TASK_URL + '\n')
    (c.fake_dir / 'exec.sleep').write_text('10', encoding='utf-8')
    assert c.assign('greet', '--submit') == 1
    assert c.state()['job'] == TASK_ID
    assert 'PROBLEM greet' in capsys.readouterr().out


def test_d2_codex_cloud_calls_close_stdin(c, monkeypatch):
    runner = c.xq.module_of('run')
    real, seen = runner.run, []

    def recording(argv, *args, **kwargs):
        if argv[:2] == ['codex', 'cloud']:
            seen.append(kwargs.get('stdin_null'))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(runner, 'run', recording)
    c.launched()
    assert seen and all(seen)


def test_d2_task_ids_never_start_with_a_dash(c):
    assert c.xq.parse_cloud_task_id('https://chatgpt.com/codex/tasks/-rf_all') is None


def test_d2_attempts_are_capped_at_four(c):
    c.configure(codex_cloud={'env': 'env-demo', 'attempts': 5})
    with pytest.raises(SystemExit, match='invalid .agents/config.json'):
        c.cli('status')


# --- reapply and second review regressions -----------------------------------------------------------------------

@pytest.mark.parametrize('greeting', ['hello', 'hello again'], ids=['same-diff', 'changed-diff'])
def test_apply_after_recollect_preserves_previous_worktree(c, tmp_path, greeting):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    first = tmp_path / 'first'
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(first)) == 0
    first_sha = c.state()['cloud_applied_sha256']
    first_branch = c.git('branch', '--show-current', cwd=first)
    diff = c.make_diff({'src/greet.txt': greeting + '\n'})
    c.respond('diff', out=diff)
    assert c.cli('codex-cloud-collect', '--id', 'greet', '--recollect') == 0
    if greeting != 'hello':
        assert c.state()['cloud_diff_sha256'] != first_sha
        c.git('commit', '-q', '-m', 'first delivery', cwd=first)
        with pytest.raises(SystemExit, match='collected diff.*not the one'):
            c.cli('verify', '--id', 'greet', '--by', 'reader', '--verdict', 'pass', '--head',
                  c.git('rev-parse', 'HEAD', cwd=first), '--evidence', 'old diff')
    second = tmp_path / 'second'
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(second)) == 0
    branch = c.git('branch', '--show-current', cwd=second)
    assert branch != first_branch
    assert branch.startswith('codex/greet-' + hashlib.sha256(diff.encode()).hexdigest()[:12])
    assert c.state()['cloud_applied_branch'] == branch
    assert c.state()['cloud_applied_sha256'] == c.state()['cloud_diff_sha256']
    assert (first / 'src/greet.txt').read_text() == 'hello\n'
    assert (second / 'src/greet.txt').read_text() == greeting + '\n'
    assert c.git('rev-parse', 'HEAD', cwd=second) == c.base


@pytest.mark.parametrize('refusal', ['git-apply', 'staged-symlink', 'staged-error'])
def test_refused_apply_removes_worktree_and_branch_and_can_retry(c, tmp_path, monkeypatch, refusal):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    module = c.xq.module_of('apply_cloud_diff')
    wt = tmp_path / 'refused'
    before = c.git('for-each-ref', 'refs/heads/')
    with monkeypatch.context() as patch:
        if refusal == 'git-apply':
            real = module.runner.run_input

            def failing(argv, *args, **kwargs):
                if '--3way' in argv:
                    return subprocess.CompletedProcess(argv, 1, '', 'simulated apply conflict')
                return real(argv, *args, **kwargs)

            patch.setattr(module.runner, 'run_input', failing)
        else:
            def refusing(checkout, base, allowed):
                os.symlink('/etc/passwd', str(Path(checkout) / 'refused-link'))
                if refusal == 'staged-error':
                    raise SystemExit('simulated staged check failure')
                return ['refused-link: staged as a symlink']

            patch.setattr(module, 'staged_problems', refusing)
        with pytest.raises(SystemExit):
            c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt))
    assert not wt.exists()
    assert str(wt) not in c.git('worktree', 'list', '--porcelain')
    assert c.git('for-each-ref', 'refs/heads/') == before
    assert not c.state().get('cloud_applied_sha256')
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt)) == 0


@pytest.mark.parametrize('alias', [False, True], ids=['direct', 'symlink-parent'])
def test_apply_refuses_paths_under_primary_checkout(c, tmp_path, alias):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    parent = c.repo
    if alias:
        parent = tmp_path / 'alias'
        parent.symlink_to(c.repo, target_is_directory=True)
    before = c.git('for-each-ref', 'refs/heads/')
    with pytest.raises(SystemExit, match='primary checkout'):
        c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(parent / 'missing/nested'))
    assert not (c.repo / 'missing').exists()
    assert c.git('for-each-ref', 'refs/heads/') == before


def test_collect_sums_repeated_sections_per_path(c):
    c.launched()
    section = ('diff --git a/src/big.txt b/src/big.txt\nnew file mode 100644\n--- /dev/null\n'
               '+++ b/src/big.txt\n@@ -0,0 +1 @@\n+' + 'x' * (600 * 1024 - 1) + '\n')
    assert c.xq.inspect_cloud_diff(section, 1 << 20)['problems'] == []
    # Separate paths each below the cap remain accepted.
    assert c.xq.inspect_cloud_diff(section + section.replace('big.txt', 'other.txt'), 1 << 20)['problems'] == []
    c.respond('diff', out=section * 2)
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 1
    assert any('src/big.txt: 1228800 bytes added' in p for p in c.state()['cloud_diff_problems'])
    with pytest.raises(SystemExit, match='problem'):
        c.cli('codex-cloud-apply', '--id', 'greet')


@pytest.mark.parametrize('payload', [b'hello\r\n', b'hello\rworld\n', b'\xff\n'], ids=['crlf', 'cr', 'non-utf8'])
def test_collect_and_apply_preserve_diff_bytes(c, tmp_path, payload):
    c.launched()
    data = (b'diff --git a/src/greet.txt b/src/greet.txt\nnew file mode 100644\n--- /dev/null\n'
            b'+++ b/src/greet.txt\n@@ -0,0 +1 @@\n+' + payload)
    (c.fake_dir / 'diff.out').write_bytes(data)
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    task = c.state()
    assert (c.repo / task['cloud_diff']).read_bytes() == data
    assert task['cloud_diff_sha256'] == hashlib.sha256(data).hexdigest()
    wt = tmp_path / 'wt'
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt)) == 0
    assert (wt / 'src/greet.txt').read_bytes() == payload


@pytest.mark.parametrize('failed_step', ['remove', 'branch'])
def test_refused_apply_records_cleanup_failures(c, tmp_path, monkeypatch, failed_step):
    c.launched()
    c.respond('diff', out=c.make_diff({'src/greet.txt': 'hello\n'}))
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    module = c.xq.module_of('apply_cloud_diff')
    wt = tmp_path / 'refused'
    real = module.runner.run

    def failing(argv, *args, **kwargs):
        command = ['worktree', 'remove'] if failed_step == 'remove' else ['branch', '-D']
        if any(argv[i:i + 2] == command for i in range(len(argv) - 1)):
            return subprocess.CompletedProcess(argv, 1, '', 'simulated cleanup failure')
        return real(argv, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(module, 'staged_problems', lambda *args: ['simulated staged refusal'])
        patch.setattr(module.runner, 'run', failing)
        with pytest.raises(SystemExit, match='simulated staged refusal'):
            c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt))
    task = c.state()
    assert task['worktree'] == str(wt.resolve())
    assert task['cloud_apply_cleanup']['branch'].startswith('codex/greet-' + task['cloud_diff_sha256'][:12])
    assert 'simulated cleanup failure' in task['cloud_apply_cleanup']['error']
    assert not task.get('cloud_applied_sha256')
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(tmp_path / 'retry')) == 0


@pytest.mark.parametrize('failure', ['timeout', 'start'])
def test_byte_capture_keeps_output_bytes_on_errors(monkeypatch, failure):
    runner = load_xq().module_of('run')

    def failing(*args, **kwargs):
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(['codex'], 1, output=b'partial\r\n', stderr=b'error\r\n')
        raise OSError('cannot start')

    monkeypatch.setattr(runner.subprocess, 'run', failing)
    result = runner.run_bytes(['codex'], timeout=1)
    assert result.returncode == 1
    assert result.stdout == (b'partial\r\n' if failure == 'timeout' else b'')
    assert isinstance(result.stderr, str) and result.stderr
