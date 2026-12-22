"""codex-cloud: Codex Cloud tasks (codex exec --cloud, exec resume --cloud, a pushed branch) under the same ledger
discipline as the other executors. Offline: a fake `codex` binary on PATH answers from files and records every argv;
the remote is a local bare repository."""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import load_xq


BRIEF_TEXT = ('# Add greeting\nResult: src/greet.txt holds the greeting.\n\n1. Write src/greet.txt.\n\n'
              '## Acceptance\nFiles: `src/greet.txt`\nChecks: cat src/greet.txt\nNotes: greet-notes.md\n')
THREAD = '0198aa11-bb22-7c33-8d44-5566778899aa'
OTHER_THREAD = '0198aa11-bb22-7c33-8d44-556677889900'
ENV_ID = 'asenvcfg_demo123'


def jsonl(*events):
    return ''.join(json.dumps(event) + '\n' for event in events)


def message(text, phase='final_answer'):
    return {'type': 'item.completed', 'item': {'type': 'agent_message', 'phase': phase, 'text': text}}


STARTED = jsonl({'type': 'thread.started', 'thread_id': THREAD}, {'type': 'turn.started'})
# As observed: plain text lines may stand between the JSONL events.
SUBMITTED = 'Reading additional input from stdin...\n' + STARTED + jsonl(message('Looking around.', 'commentary'))
ACTIVE = 'Error: remote thread already has an active turn\n'


def answer(status='done', head=None, summary='Greeting written', text=None):
    """What a turn prints when the thread answers with a final answer."""
    line = 'XQ-RESULT: ' + json.dumps({'status': status, 'head': head, 'summary': summary})
    return STARTED + jsonl(message(line if text is None else text), {'type': 'turn.completed', 'usage': {}})


FAKE_CODEX = r'''
import json, os, sys
folder = os.environ['FAKE_CODEX']
args = sys.argv[1:]
with open(os.path.join(folder, 'calls.jsonl'), 'a', encoding='utf-8') as stream:
    stream.write(json.dumps(args) + '\n')
name = {('exec', '--cloud'): 'exec', ('exec', 'resume'): 'resume', ('exec', '--help'): 'help',
        ('--version',): 'version'}.get(tuple(args[:2]), 'other')
def read(suffix, default=''):
    path = os.path.join(folder, name + suffix)
    return open(path, encoding='utf-8').read() if os.path.exists(path) else default
if name in ('exec', 'resume'):
    with open(os.path.join(folder, 'stdin.log'), 'a') as stream:
        stream.write('{}:{}\n'.format(name, len(sys.stdin.read())))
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

    diffs = []

    def canned_diff(data):
        """Collect these exact bytes instead of the branch's diff: malformed patches git itself never writes."""
        def branch_diff(root, task):
            diffs.append(task['id'])
            return data
        monkeypatch.setattr(xq.module_of('branch_diff'), 'branch_diff', branch_diff)

    def respond(name, out='', rc=0, err=''):
        if name == 'diff':
            return canned_diff(out.encode('utf-8'))
        (fake_dir / (name + '.out')).write_text(out, encoding='utf-8')
        (fake_dir / (name + '.rc')).write_text(str(rc), encoding='utf-8')
        (fake_dir / (name + '.err')).write_text(err, encoding='utf-8')

    def calls(name=None):
        path = fake_dir / 'calls.jsonl'
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
        starts = {'exec': ['exec', '--cloud'], 'resume': ['exec', 'resume']}
        return [row for row in rows if name is None or row[:2] == starts[name]]

    def configure(**data):
        data.setdefault('codex_cloud', {'env': ENV_ID, 'attempts': 1})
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

    def deliver(files=None, tid='greet', start=None, symlinks=None):
        """What the cloud task does: commit on codex/xq-<id> from the base and push it; returns the head."""
        git('checkout', '-q', '-b', 'scratch-delivery', start or base)
        for name, text in ({'src/greet.txt': 'hello\n'} if files is None else files).items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding='utf-8')
            git('add', '--', name)
        for name, target in (symlinks or {}).items():
            os.symlink(target, str(repo / name))
            git('add', '--', name)
        git('commit', '-q', '-m', tid + ': delivery')
        git('push', '-q', '--force', 'origin', 'HEAD:refs/heads/codex/xq-' + tid)
        head = git('rev-parse', 'HEAD')
        git('checkout', '-q', 'main')
        git('branch', '-q', '-D', 'scratch-delivery')
        return head

    def installed(version='codex-cli 0.179.0\n', usage='Options:\n      --cloud      Run in Codex Cloud\n'):
        respond('version', out=version)
        respond('help', out=usage)

    def submitted(tid='greet'):
        respond('exec', out=SUBMITTED)
        assert assign(tid, '--submit') == 0

    def launched(tid='greet', files=None, symlinks=None):
        submitted(tid)
        head = deliver(files, tid, symlinks=symlinks)
        respond('resume', out=answer(head=head))
        assert cli('poll', '--id', tid) == 0
        return head

    configure()
    return SimpleNamespace(**locals())


# --- configuration -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('env', [None, 'AI Video Studio', 'env-demo', 'ccarenv_b64_example',
                                 'https://chatgpt.com/codex/settings/environment/asenvcfg_1'])
def test_env_is_optional_and_only_an_id_is_passed(c, capsys, env):
    """codex exec --cloud fails on a name, so a configured name warns and the environment is inferred."""
    c.configure(codex_cloud={} if env is None else {'env': env})
    c.submitted()
    argv = c.calls('exec')[0]
    assert argv[:4] == ['exec', '--cloud', '--json', '--'] and len(argv) == 5
    captured = capsys.readouterr()
    assert ('WARN codex_cloud.env' in captured.err) is (env is not None)
    assert 'inferred from origin' in captured.out
    assert c.state()['env'] is None


def test_attempts_above_one_are_refused_but_the_config_stays_valid(c):
    c.configure(codex_cloud={'env': ENV_ID, 'attempts': 2})
    assert c.cli('status') == 0
    for option in ('--submit', '--dry-run'):
        with pytest.raises(SystemExit, match='one attempt'):
            c.assign('greet', option)
    assert c.calls() == [] and c.state() == {}


def test_branch_must_be_the_origin_default_branch(c):
    c.git('push', '-q', 'origin', 'main:refs/heads/briefs')
    c.configure(codex_cloud={'branch': 'briefs'})
    with pytest.raises(SystemExit, match='not the origin default branch'):
        c.assign('greet', '--submit')
    # The remote's own HEAD decides, not a stale local origin/HEAD.
    c.git('symbolic-ref', 'HEAD', 'refs/heads/briefs', cwd=c.remote)
    c.configure(codex_cloud={'branch': 'main'})
    with pytest.raises(SystemExit, match='not the origin default branch'):
        c.assign('greet', '--submit')
    assert c.calls() == [] and c.state() == {}


def test_an_existing_delivery_branch_refuses_the_id(c):
    c.deliver()
    with pytest.raises(SystemExit, match='already has the delivery branch codex/xq-greet'):
        c.assign('greet', '--submit')
    assert c.calls() == [] and c.state() == {}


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
    c.respond('exec', out=SUBMITTED)
    assert c.assign('greet', '--submit') == 0
    exec_calls = c.calls('exec')
    assert len(exec_calls) == 1
    argv = exec_calls[0]
    assert argv[:6] == ['exec', '--cloud', '--env', ENV_ID, '--json', '--'] and len(argv) == 7
    query = argv[6]
    # Composed exactly like compose: the context file first, then the brief, each between xq delimiters.
    assert query.index('BEGIN xq context docs/context.md') < query.index('BEGIN xq brief .agents/briefs/greet.md')
    assert 'Project context: be brief.' in query and BRIEF_TEXT in query
    # Then how to deliver: the pinned base, the one branch, no PR, the result line.
    delivery = query[query.index('BEGIN xq delivery greet'):]
    assert query.index(BRIEF_TEXT) < query.index(delivery)
    for part in (c.base, 'git push origin HEAD:refs/heads/codex/xq-greet', 'Never push main', 'pull request',
                 'XQ-RESULT: {"status":"done|failed|blocked"'):
        assert part in delivery
    task = c.state()
    assert task['executor'] == 'codex-cloud' and task['status'] == 'running'
    assert task['base'] == c.base and task['branch'] == 'main' and task['env'] == ENV_ID
    assert task['job'] == THREAD
    assert task['prompt_sha256'] == hashlib.sha256(query.encode('utf-8')).hexdigest()
    raw = c.repo / task['cloud_exec_output']
    assert raw.is_file() and THREAD in raw.read_text(encoding='utf-8')
    assert task['cloud_exec_sha256'] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert task['observation']['state'] == 'running'
    # The private output stays out of Git.
    assert subprocess.run(['git', 'check-ignore', '-q', task['cloud_exec_output']], cwd=str(c.repo)).returncode == 0
    assert THREAD in capsys.readouterr().out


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
    c.respond('exec', out=SUBMITTED)
    assert c.cli('assign', '--id', 'loose', '--executor', 'codex-cloud', '--brief', '.agents/briefs/loose.md',
                 '--submit') == 0
    err = capsys.readouterr().err
    assert 'brief-lint:' in err and 'Result:' in err


def test_assign_dry_run_prints_the_command_and_writes_nothing(c, capsys):
    assert c.assign('greet', '--dry-run') == 0
    out = capsys.readouterr().out
    assert 'codex exec --cloud --env ' + ENV_ID + ' --json --' in out and 'codex/xq-greet' in out
    assert c.calls() == []
    assert c.xq.state(c.repo) == {}


@pytest.mark.parametrize('output', ['all good\n', THREAD + '\n', jsonl({'type': 'turn.started'}, message('hi')),
                                    jsonl({'type': 'thread.started', 'thread_id': '--rf'}, {'type': 'turn.started'}),
                                    jsonl({'type': 'thread.started'})])
def test_exec_without_a_thread_id_records_unknown_and_reserves_the_id(c, capsys, output):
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
    assert 'PROBLEM greet' in out and 'Codex web' in out and 'not logged in' in out
    assert c.cli('finish', '--id', 'greet', '--status', 'failed', '--summary', 'exec failed') == 0
    assert c.cli('close', '--id', 'greet', '--reason', 'dropped') == 0
    with pytest.raises(SystemExit, match='fresh'):
        c.assign('greet', '--submit', '--force')
    assert len(c.calls('exec')) == 1


def test_queued_records_backlog_without_exec_then_promotes(c):
    assert c.assign('greet', '--queued') == 0
    assert c.calls() == [] and c.state()['status'] == 'queued'
    c.respond('exec', out=SUBMITTED)
    assert c.assign('greet', '--submit') == 0
    assert len(c.calls('exec')) == 1 and c.state()['job'] == THREAD


def test_assign_refuses_worktree_job_and_read_only(c, tmp_path):
    for extra in (('--job', 'x'), ('--read-only',), ('--worktree', str(tmp_path)), ('--prompt', 'x.md')):
        with pytest.raises(SystemExit, match='codex-cloud'):
            c.assign('greet', *extra)
    assert c.calls() == []


# --- slots, idle, live processes -----------------------------------------------------------------------------------

def test_slot_limit_is_its_own_and_does_not_count_as_local_codex(c, capsys):
    c.configure(limits={'codex-cloud': 1})
    c.respond('exec', out=SUBMITTED)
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
    c.respond('exec', out=SUBMITTED)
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
    assert live('codex', ['codex', 'exec', '--cloud', '--json', '--', 'q']) is False
    assert live('node', ['node', 'codex.js', 'exec', 'resume', '--cloud', '--json', THREAD, 'q']) is False
    assert live('codex', ['codex', 'exec', 'q']) is True
    # A local run whose prompt mentions --cloud still holds a local slot.
    assert live('codex', ['codex', 'exec', 'explain', '--cloud']) is True
    assert live('codex', ['codex', 'exec', 'resume', 'x', '--cloud']) is True


# --- poll ----------------------------------------------------------------------------------------------------------

SHA = 'a' * 40


@pytest.mark.parametrize('text, expected', [
    ('Work is done.\nXQ-RESULT: {"status":"done","head":"' + SHA + '","summary":"ok"}', ('done', SHA)),
    ('`XQ-RESULT: {"status":"blocked","head":null,"summary":"no push"}`', ('blocked', None)),
    ('XQ-RESULT: {"status":"failed","head":null}', ('failed', None)),
    (None, None),
    ('all done', None),
    ('XQ-RESULT: done', None),
    ('XQ-RESULT: ["done"]', None),
    ('XQ-RESULT: {"status":["done"],"head":null}', None),
    ('XQ-RESULT: {"status":"ready","head":"' + SHA + '"}', None),
    ('XQ-RESULT: {"status":"done","head":null}', None),
    ('XQ-RESULT: {"status":"done","head":"abc1234"}', None),
    ('XQ-RESULT: {"status":"done","head":"' + SHA + '"}\nXQ-RESULT: {"status":"failed","head":null}', None),
    ('I will end with XQ-RESULT: {"status":"done","head":"' + SHA + '"}', None),
])
def test_result_parser_is_defensive(c, text, expected):
    report, reason = c.xq.parse_result(text)
    assert (report and (report['status'], report['head'])) == expected
    assert bool(reason) is (expected is None)


def test_only_a_final_answer_counts_as_the_result(c):
    line = 'XQ-RESULT: {"status":"done","head":"' + SHA + '","summary":"x"}'
    events = c.xq.exec_events('noise\n' + jsonl(message(line, 'commentary'), {'type': 'item.completed', 'item': None}))
    assert len(events) == 2 and c.xq.final_text(events) is None
    assert c.xq.final_text(events + c.xq.exec_events(jsonl(message(line)))) == line


def test_poll_running_then_done_when_the_branch_is_at_the_reported_head(c, capsys):
    c.submitted()
    c.respond('resume', rc=1, err=ACTIVE)
    assert c.cli('poll', '--id', 'greet') == 0
    assert c.state()['status'] == 'running' and c.state()['observation']['state'] == 'running'
    argv = c.calls('resume')[-1]
    assert argv[:5] == ['exec', 'resume', '--cloud', '--json', THREAD] and len(argv) == 6
    assert 'Do not change, commit or push anything' in argv[5]
    head = c.deliver()
    c.respond('resume', out=answer(head=head))
    assert c.cli('poll', '--executor', 'codex-cloud') == 0
    task = c.state()
    assert task['status'] == 'done' and 'codex-cloud-collect' in task['summary']
    assert task['cloud_head'] == head and task['cloud_branch'] == 'codex/xq-greet'
    assert not task.get('head')  # The delivery is the commit the lead makes of the applied diff.


@pytest.mark.parametrize('status', ['failed', 'blocked'])
def test_poll_records_failed_and_blocked_as_failed_with_the_reason(c, status):
    c.submitted()
    c.respond('resume', out=answer(status, summary='push was impossible'))
    assert c.cli('poll', '--id', 'greet') == 0
    assert c.state()['status'] == 'failed'
    assert status in c.state()['summary'] and 'push was impossible' in c.state()['summary']


@pytest.mark.parametrize('out, rc, err, observed', [
    ('something new happened\n', 0, '', 'unknown'),
    ('', 0, '', 'unknown'),
    (STARTED, 0, '', 'unknown'),
    (answer(text='I finished everything.'), 0, '', 'unknown'),
    (answer(head=SHA).replace(THREAD, OTHER_THREAD), 0, '', 'unknown'),
    ('', 1, 'network down', 'unavailable'),
    (answer(head=SHA), 1, '', 'unavailable'),
    # An agent that only writes about an active turn is not the CLI saying so.
    (STARTED + jsonl(message(ACTIVE)), 1, '', 'unavailable'),
    (answer(text=ACTIVE), 0, '', 'unknown'),
])
def test_unclear_answers_never_finish_a_task(c, capsys, out, rc, err, observed):
    c.submitted()
    c.respond('resume', out=out, rc=rc, err=err)
    assert c.cli('poll', '--id', 'greet') == 1
    task = c.state()
    assert task['status'] == 'running' and task['observation']['state'] == observed
    shown = capsys.readouterr().out
    assert 'PROBLEM greet' in shown and 'poll.txt' in shown


def test_done_needs_the_pushed_branch_at_the_reported_head(c, capsys):
    c.submitted()
    c.respond('resume', out=answer(head=SHA))
    assert c.cli('poll', '--id', 'greet') == 1  # Nothing pushed.
    assert c.state()['status'] == 'running' and c.state()['observation']['state'] == 'unavailable'
    head = c.deliver()
    assert c.cli('poll', '--id', 'greet') == 1  # Pushed, but not what was reported.
    assert c.state()['status'] == 'running' and c.state()['observation']['state'] == 'unknown'
    assert 'reported head aaaaaaaaaaaa but origin branch codex/xq-greet is at ' + head[:12] in capsys.readouterr().out
    assert len(c.calls('resume')) == 1  # The kept answer is rechecked without another turn.


def test_an_answer_seen_by_submit_needs_no_status_turn(c):
    c.respond('exec', out=answer('failed', summary='no such file'))
    assert c.assign('greet', '--submit') == 0
    assert c.state()['status'] == 'running'
    assert c.cli('poll', '--id', 'greet') == 0
    assert c.state()['status'] == 'failed' and c.calls('resume') == []


def test_a_task_of_the_old_cli_is_not_polled(c, capsys):
    c.xq.append_many(c.repo, [dict(event='assign', id='old', executor='codex-cloud', brief=str(c.brief), queued=False,
                                   job='task_e_6740aa11bb22cc33')])
    assert c.cli('poll', '--id', 'old') == 1
    assert 'not a thread id' in capsys.readouterr().out and c.calls() == []


def test_plain_poll_does_not_contact_codex_cloud(c):
    c.submitted()
    c.cli('poll')
    assert c.calls('resume') == []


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
    c.respond('exec', out=SUBMITTED)
    assert c.assign('greet', '--submit') == 0
    with pytest.raises(SystemExit, match='running'):
        c.cli('codex-cloud-collect', '--id', 'greet')
    c.respond('diff')
    with pytest.raises(SystemExit, match='running'):
        c.cli('codex-cloud-collect', '--id', 'greet')
    assert c.diffs == []


def test_collect_diffs_the_pushed_branch_against_the_recorded_base(c, tmp_path, monkeypatch):
    """The real path: fetch codex/xq-<id>, git diff --binary base head, whatever the user's diff config says."""
    payload = 'hello\r\n\u017c\n'
    for key, value in (('diff.noprefix', 'true'), ('diff.external', '/usr/bin/false'), ('color.diff', 'always'),
                       ('diff.submodule', 'log')):
        c.git('config', key, value)
    head = c.launched(files={'src/greet.txt': payload, 'package.json': '{}\n'})
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 0
    task = c.state()
    assert task['cloud_diff_head'] == head and task['cloud_diff_paths'] == ['package.json', 'src/greet.txt']
    assert task['cloud_diff'].endswith('codex-cloud/greet.diff')
    wt = tmp_path / 'wt'
    assert c.cli('codex-cloud-apply', '--id', 'greet', '--worktree', str(wt)) == 0
    assert (wt / 'src/greet.txt').read_bytes() == payload.encode('utf-8')
    assert not (c.repo / 'package.json').exists()


def test_collect_refuses_a_symlink_or_submodule_on_the_pushed_branch(c, capsys):
    c.git('config', 'diff.submodule', 'log')
    c.submitted()
    c.git('checkout', '-q', '-b', 'scratch-delivery', c.base)
    c.git('update-index', '--add', '--cacheinfo', '160000,' + c.base + ',vendor')
    os.symlink('/etc/passwd', str(c.repo / 'src/link'))
    c.git('add', 'src/link')
    c.git('commit', '-q', '-m', 'greet: special files')
    head = c.git('rev-parse', 'HEAD')
    c.git('push', '-q', 'origin', 'HEAD:refs/heads/codex/xq-greet')
    c.git('checkout', '-q', 'main')
    c.respond('resume', out=answer(head=head))
    assert c.cli('poll', '--id', 'greet') == 0
    assert c.cli('codex-cloud-collect', '--id', 'greet') == 1
    problems = ' '.join(c.state()['cloud_diff_problems'])
    assert 'src/link: symlink' in problems and 'vendor: submodule pointer' in problems


def test_collect_refuses_a_branch_without_the_base_or_moved_since(c):
    c.submitted()
    c.git('checkout', '-q', '--orphan', 'unrelated')
    c.git('commit', '-q', '-m', 'unrelated root')
    other = c.git('rev-parse', 'HEAD')
    c.git('checkout', '-q', 'main')
    head = c.deliver(start=other)
    c.respond('resume', out=answer(head=head))
    assert c.cli('poll', '--id', 'greet') == 0
    with pytest.raises(SystemExit, match='does not contain the recorded base'):
        c.cli('codex-cloud-collect', '--id', 'greet')
    c.deliver({'src/greet.txt': 'later push\n'})
    with pytest.raises(SystemExit, match='moved to'):
        c.cli('codex-cloud-collect', '--id', 'greet')
    assert not c.state().get('cloud_diff')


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
    c.installed()
    for offline in ([], ['--offline']):
        assert c.cli('doctor', *offline, '--need', 'codex-cloud') == 0
        out = capsys.readouterr().out
        assert 'OK codex_cloud.env: ' + ENV_ID in out and 'OK Codex CLI version: 0.179.0' in out
        assert 'OK codex exec --cloud: available' in out and 'is not probed' in out
    # Only local questions, never a cloud run.
    assert all(call in (['--version'], ['exec', '--help']) for call in c.calls())
    c.configure(codex_cloud={})
    assert c.cli('doctor', '--offline', '--need', 'codex-cloud') == 0
    assert 'OK codex_cloud.env: unset (inferred from origin)' in capsys.readouterr().out


@pytest.mark.parametrize('version, usage, missing', [
    ('codex-cli 0.174.9\n', '      --cloud\n', 'Codex CLI version: 0.174.9'),
    ('nonsense\n', '      --cloud\n', 'Codex CLI version: nonsense'),
    ('codex-cli 0.179.0\n', '      --cloud-other\n', 'codex exec --cloud: not listed'),
])
def test_doctor_needs_a_codex_with_exec_cloud(c, capsys, version, usage, missing):
    assert c.cli('init') == 0
    c.installed(version, usage)
    assert c.cli('doctor', '--need', 'codex-cloud') == 1
    assert 'MISSING ' + missing in capsys.readouterr().out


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
    assert all(call in (['--version'], ['exec', '--help']) for call in c.calls())


def test_doctor_warns_about_an_environment_name(c, capsys):
    assert c.cli('init') == 0
    c.installed()
    c.configure(codex_cloud={'env': 'AI Video Studio'})
    assert c.cli('doctor', '--need', 'codex-cloud') == 0
    out = capsys.readouterr().out
    assert 'WARN codex_cloud.env "AI Video Studio" is not an environment id' in out
    assert 'OK codex_cloud.env' not in out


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
    assert len(c.diffs) == 2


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
    c.respond('exec', out=SUBMITTED)
    (c.fake_dir / 'exec.snapshot').write_text(str(c.repo / '.agents/ledger.jsonl'), encoding='utf-8')
    assert c.assign('greet', '--submit') == 0
    at_exec = [json.loads(line) for line in (c.fake_dir / 'exec.ledger').read_text().splitlines()]
    assert any(row.get('cloud_submit_started') for row in at_exec)
    assert not any(row.get('job') for row in at_exec)
    assert c.state()['cloud_submit_started'] and c.state()['job'] == THREAD


def slow_exec(c, monkeypatch, out, timeout):
    """codex prints out, then stays: the remote turn goes on while the local client would only wait."""
    monkeypatch.setattr(c.xq.module_of('CODEX_CLOUD_EXEC_TIMEOUT'), 'CODEX_CLOUD_EXEC_TIMEOUT', timeout)
    c.respond('exec', out=out)
    (c.fake_dir / 'exec.sleep').write_text('30', encoding='utf-8')


def test_d2_exec_timeout_keeps_partial_output(c, monkeypatch, capsys):
    slow_exec(c, monkeypatch, jsonl({'type': 'thread.started', 'thread_id': THREAD}), 2)
    assert c.assign('greet', '--submit') == 1
    assert c.state()['job'] == THREAD and c.state()['cloud_exec_ended'] == 'timeout'
    assert c.state()['observation']['state'] == 'unknown'
    assert 'PROBLEM greet' in capsys.readouterr().out


def test_submit_detaches_after_the_first_item_or_the_bounded_wait(c, monkeypatch):
    slow_exec(c, monkeypatch, SUBMITTED, 25)
    started = time.monotonic()
    assert c.assign('greet', '--submit') == 0
    assert time.monotonic() - started < 20
    assert c.state()['cloud_exec_ended'] == 'stopped' and c.state()['observation']['state'] == 'running'
    c.configure(limits={'codex-cloud': 5})
    slow_exec(c, monkeypatch, STARTED, 2)  # The turn runs, but the environment is still starting.
    assert c.assign('slow', '--submit') == 0
    assert c.state('slow')['cloud_exec_ended'] == 'timeout' and c.state('slow')['job'] == THREAD


def test_the_thread_id_is_recorded_before_the_submission_returns(c, monkeypatch):
    """A crash while waiting for the first item must not lose the id."""
    module, seen = c.xq.module_of('SubmissionWatch'), []

    def crashing(argv, on_line, **kwargs):
        on_line(jsonl({'type': 'thread.started', 'thread_id': THREAD}))
        seen.append(c.state()['job'])
        raise KeyboardInterrupt

    monkeypatch.setattr(module.runner, 'run_lines', crashing)
    with pytest.raises(KeyboardInterrupt):
        c.assign('greet', '--submit')
    assert seen == [THREAD] and c.state()['job'] == THREAD
    with pytest.raises(SystemExit, match='already'):
        c.assign('greet', '--submit')


def test_run_lines_ends_only_its_own_child(c, tmp_path):
    """The child is terminated; a process it left behind is not signalled."""
    script = tmp_path / 'parent.py'
    script.write_text('import subprocess, sys, time\n'
                      'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
                      'print(child.pid, flush=True)\ntime.sleep(60)\n', encoding='utf-8')
    result = c.xq.run_lines([sys.executable, str(script)], lambda line: True, timeout=30)
    assert result.ended == 'stopped' and result.returncode != 0
    left = int(result.stdout)
    os.kill(left, 0)  # Still alive.
    os.kill(left, signal.SIGKILL)


def test_d2_codex_cloud_calls_close_stdin(c):
    """The stub records whether its stdin was at end of file at once."""
    c.launched()
    lines = (c.fake_dir / 'stdin.log').read_text(encoding='utf-8').split()
    assert lines == ['exec:0', 'resume:0']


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
    c.canned_diff(data)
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
