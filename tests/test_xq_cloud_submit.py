"""cloud-envelope --submit: xq starts the Claude Code web session itself with `claude --cloud` under a
pseudo-terminal. Offline: a fake `claude` binary on PATH that, like the real one, refuses to run without a terminal;
the remote is a local bare repository."""
import json
import os
from pathlib import Path
import sys
import time

import pytest

from test_xq_codex_cloud import c  # noqa: F401  (the fixture this module builds on)


if os.name == 'nt':
    pytest.skip('needs a pseudo-terminal', allow_module_level=True)

GO = 'tak, zrób oba zadania i wypchnij gałąź'
SID = 'session_01AbCdEfGh23'
BATCH = '.agents/briefs/batch.md'
FAKE_CLAUDE = r'''
import json, os, sys, time
folder = os.environ['FAKE_CLAUDE']
if not (sys.stdin.isatty() and sys.stdout.isatty()):
    sys.exit('Error: --cloud requires an interactive terminal')
open('/dev/tty').close()  # A controlling terminal, not only a tty on stdin.
with open(os.path.join(folder, 'calls.jsonl'), 'a', encoding='utf-8') as stream:
    stream.write(json.dumps(dict(argv=sys.argv[1:], cwd=os.getcwd(), columns=os.get_terminal_size().columns)) + '\n')
with open(os.environ['FAKE_LEDGER'], encoding='utf-8') as source, open(os.path.join(folder, 'ledger'), 'w') as copy:
    copy.write(source.read())
sys.stdout.write(open(os.path.join(folder, 'out'), encoding='utf-8').read())
sys.stdout.flush()
time.sleep(float(os.environ.get('FAKE_CLAUDE_SLEEP', '0')))
sys.exit(int(os.environ.get('FAKE_CLAUDE_RC', '0')))
'''


def screen(*sessions):
    """The observed output: escape sequences, spaces drawn as cursor moves, the ahead-of-origin warning."""
    text = '\x1b[?25l\x1b[2K\x1b[33mWarning:\x1b[39m local branch is ahead of origin\r\n'
    for sid in sessions:
        url = 'https://claude.ai/code/' + sid + '?from=cli&m=0'
        text += ('\x1b[32mCreated\x1b[1Ccloud session:\x1b[39m Batch session_branch work\r\n'
                 'View: \x1b]8;;' + url + '\x07\x1b[4m' + url + '\x1b[24m\x1b]8;;\x07\r\n'
                 'Resume\x1b[1Cwith:\x1b[1Cclaude --teleport\x1b[1C' + sid + '\x1b[0m\r\n')
    return text + '\x1b[?25h'


@pytest.fixture
def s(c, tmp_path, monkeypatch):  # noqa: F811
    (c.repo / BATCH).write_text('## a\nFirst task.\n## b\nSecond task.\n', encoding='utf-8')
    c.git('add', BATCH)
    c.git('commit', '-q', '-m', 'batch brief')
    c.git('push', '-q', 'origin', 'main')
    folder = tmp_path / 'fake-claude'
    folder.mkdir()
    claude = c.bin_dir / 'claude'
    claude.write_text('#!' + sys.executable + '\n' + FAKE_CLAUDE, encoding='utf-8')
    claude.chmod(0o755)
    monkeypatch.setenv('FAKE_CLAUDE', str(folder))
    monkeypatch.setenv('FAKE_LEDGER', str(c.repo / '.agents/ledger.jsonl'))
    (folder / 'out').write_text(screen(SID), encoding='utf-8')

    def submit(*extra, ids=('a', 'b')):
        return c.cli('cloud-envelope', '--brief', BATCH, '--tasks', *ids, *(extra or ('--submit', '--go', GO)))

    def calls():
        path = folder / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    c.claude, c.submit, c.claude_calls = folder, submit, calls
    return c


def untouched(s):
    return s.claude_calls() == [] and s.xq.state(s.repo) == {}


def test_submit_starts_one_session_and_records_it(s, capsys):
    assert s.submit() == 0
    out = capsys.readouterr().out
    url = 'https://claude.ai/code/' + SID
    assert url in out and 'cloud-collect --discover --batch batch' in out
    call, = s.claude_calls()
    assert call['argv'][0] == '--cloud' and len(call['argv']) == 2
    assert Path(call['cwd']).resolve() == s.repo and call['columns'] >= 200
    prompt = call['argv'][1]
    base = s.git('rev-parse', 'HEAD')
    assert prompt.startswith('BATCH batch: tasks a → b. Base commit ' + base)
    authorization = prompt[prompt.index('AUTHORIZATION from the user'):]
    assert json.dumps(GO, ensure_ascii=False) in authorization
    assert 'push URL is exactly ' + str(s.remote) in authorization
    assert "this session's own claude/ branch" in authorization and 'does not cover main' in authorization
    for tid in ('a', 'b'):
        task = s.state(tid)
        assert task['executor'] == 'cloud' and task['status'] == 'running' and task['base'] == base
        assert task['session_id'] == SID and task['session_url'] == url and task['cloud_go'] == GO
        assert task['observation']['state'] == 'running'
    raw = s.repo / s.state('a')['cloud_submit_output']
    assert '\x1b' in raw.read_text(encoding='utf-8')
    assert s.git('check-ignore', s.state('a')['cloud_submit_output'])
    # Assignments and the receipt were on disk before the call, without a session yet.
    before = (s.claude / 'ledger').read_text(encoding='utf-8')
    assert before.count('cloud_submit_started') == 2 and SID not in before


def test_status_shows_the_session_url(s, capsys):
    assert s.submit() == 0
    capsys.readouterr()
    assert s.cli('status', '--id', 'a') == 0
    assert 'session_url=https://claude.ai/code/' + SID in capsys.readouterr().out
    assert s.cli('status', '--executor', 'cloud', '--json') == 0
    assert {t['session_url'] for t in json.loads(capsys.readouterr().out)['tasks']} == {
        'https://claude.ai/code/' + SID}


def test_dry_run_prints_the_prompt_and_records_nothing(s, capsys):
    before = sorted(p for p in (s.repo / '.agents').rglob('*') if p.is_file() and p.suffix != '.lock')
    for extra in (('--dry-run',), ('--submit', '--dry-run', '--go', GO)):
        assert s.submit(*extra) == 0
    out = capsys.readouterr().out
    assert 'claude --cloud' in out and 'BATCH batch' in out and GO in out and 'nothing recorded' in out
    assert untouched(s)
    assert sorted(p for p in (s.repo / '.agents').rglob('*') if p.is_file() and p.suffix != '.lock') == before


def test_a_second_submission_of_the_same_ids_is_refused(s):
    assert s.submit() == 0
    with pytest.raises(SystemExit, match='use a new id'):
        s.submit()
    assert len(s.claude_calls()) == 1


@pytest.mark.parametrize('out', ['', 'Please sign in\r\n', screen(SID, 'session_02ZyXwVuTs98'),
                                 'session_branch session_01AbCdEfGh23\r\n'])
def test_no_single_session_is_a_problem_and_never_retried(s, capsys, out):
    (s.claude / 'out').write_text(out, encoding='utf-8')
    assert s.submit() == 1
    shown = capsys.readouterr().out
    assert 'PROBLEM a, b' in shown and 'Never submit these ids again' in shown
    for tid in ('a', 'b'):
        assert not s.state(tid).get('session_id') and s.state(tid)['observation']['state'] == 'unknown'
    with pytest.raises(SystemExit, match='use a new id'):
        s.submit()
    assert len(s.claude_calls()) == 1


def test_a_failed_exit_keeps_the_session_it_printed(s, monkeypatch, capsys):
    monkeypatch.setenv('FAKE_CLAUDE_RC', '3')
    assert s.submit() == 1
    assert SID in capsys.readouterr().out
    assert s.state('a')['session_id'] == SID and s.state('a')['observation']['state'] == 'unknown'


def test_a_client_that_waits_forever_is_ended(s, monkeypatch, capsys):
    monkeypatch.setattr(s.xq.module_of('CLAUDE_CLOUD_TIMEOUT'), 'CLAUDE_CLOUD_TIMEOUT', 3)
    monkeypatch.setenv('FAKE_CLAUDE_SLEEP', '60')
    (s.claude / 'out').write_text('Do you trust this folder?\r\n', encoding='utf-8')
    started = time.monotonic()
    assert s.submit() == 1
    assert time.monotonic() - started < 40
    assert 'timed out after 3 s' in capsys.readouterr().out
    assert 'Do you trust' in (s.repo / s.state('a')['cloud_submit_output']).read_text(encoding='utf-8')


# --- refusals before anything is recorded ---------------------------------------------------------------------------

def test_the_checkout_must_be_main_level_with_origin(s, tmp_path, monkeypatch):
    s.git('checkout', '-q', '-b', 'feature')
    with pytest.raises(SystemExit, match='is on feature, not on main'):
        s.submit()
    s.git('checkout', '-q', '--detach')
    with pytest.raises(SystemExit, match='detached HEAD'):
        s.submit()
    s.git('checkout', '-q', 'main')
    s.git('commit', '-q', '--allow-empty', '-m', 'not pushed')
    with pytest.raises(SystemExit, match='origin has'):
        s.submit()
    s.git('reset', '-q', '--hard', 'HEAD~1')
    # The current directory decides, not the primary checkout.
    linked = tmp_path / 'linked'
    s.git('worktree', 'add', '-q', '-b', 'other', str(linked))
    monkeypatch.chdir(linked)
    with pytest.raises(SystemExit, match='is on other, not on main'):
        s.submit()
    assert untouched(s)


def test_another_repository_or_no_repository_is_refused(s, tmp_path, monkeypatch):
    monkeypatch.setenv('XQ_ROOT', str(s.repo))
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    with pytest.raises(SystemExit, match='not inside a Git checkout'):
        s.submit()
    s.git('init', '-q', '-b', 'main', cwd=outside)
    with pytest.raises(SystemExit, match='another repository'):
        s.submit()
    assert untouched(s)


def test_origin_needs_exactly_one_push_url_and_no_mirror(s):
    s.git('config', '--add', 'remote.origin.pushurl', str(s.remote))
    s.git('config', '--add', 'remote.origin.pushurl', 'https://example.invalid/other.git')
    with pytest.raises(SystemExit, match='exactly one push URL to authorize; found 2'):
        s.submit()
    s.git('config', '--unset-all', 'remote.origin.pushurl')
    s.git('config', 'remote.origin.mirror', 'true')
    with pytest.raises(SystemExit, match='mirror'):
        s.submit()
    assert untouched(s)


@pytest.mark.parametrize('extra, match', [
    (('--submit',), '--go'), (('--submit', '--go', '  '), '--go'), (('--submit', '--go', 'ok\x1b[2J'), 'printable'),
    (('--go', GO), '--submit'), (('--submit', '--go', GO, '--branch', 'claude/x'), 'drop --branch'),
    (('--submit', '--go', GO, '--reprint'), '--reprint'),
])
def test_option_refusals(s, extra, match):
    with pytest.raises(SystemExit, match=match):
        s.submit(*extra)
    assert untouched(s)


def test_a_missing_claude_records_nothing(s, monkeypatch):
    module = s.xq.module_of('submit_envelope')
    monkeypatch.setattr(module.shutil, 'which', lambda name: None)
    with pytest.raises(SystemExit, match='claude is not on PATH'):
        s.submit()
    assert untouched(s)


@pytest.mark.parametrize('url, shown', [
    ('https://user:secret@github.com/o/r.git', 'https://github.com/o/r.git'),
    ('https://ghp_token@github.com/o/r.git?x=secret#y', 'https://github.com/o/r.git'),
    ('ssh://git:secret@github.com:22/o/r.git', 'ssh://git@github.com:22/o/r.git'),
    ('git@github.com:o/r.git', 'git@github.com:o/r.git'),
    ('/srv/r.git', '/srv/r.git'),
])
def test_the_authorized_url_has_no_credentials(s, url, shown):
    assert s.xq.public_url(url) == shown


# --- without --submit, and the terminal runner ----------------------------------------------------------------------

def test_without_submit_the_envelope_is_only_printed(s, capsys):
    assert s.cli('cloud-envelope', '--brief', BATCH, '--tasks', 'a') == 0
    captured = capsys.readouterr()
    assert captured.out.startswith('BATCH batch: tasks a.') and 'AUTHORIZATION' not in captured.out
    assert 'paste as /goal' in captured.err and s.claude_calls() == []
    assert not s.state('a').get('cloud_submit_started')


def test_run_pty_returns_all_output_and_the_exit_code(s, tmp_path):
    script = tmp_path / 'long.py'
    script.write_text('import sys\nfor n in range(5000):\n    print("line", n)\nsys.exit(7)\n', encoding='utf-8')
    result = s.xq.run_pty([sys.executable, str(script)], timeout=60)
    assert result.returncode == 7 and result.stdout.count('line') == 5000 and 'line 4999' in result.stdout
    missing = s.xq.run_pty([str(tmp_path / 'missing')])
    assert missing.returncode == 1 and missing.stderr
