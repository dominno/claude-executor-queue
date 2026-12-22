"""Starting a Claude Code web session for an envelope (ADAPTERS): cloud-envelope --submit runs `claude --cloud`.

The command insists on an interactive terminal, so it runs under a pseudo-terminal nobody types into. It clones the
pushed current branch, so xq starts it only from the selected main branch, level with origin. The assignments and a
submit-started receipt are written before the call; whatever happens after it, the ids stay used and nothing is
retried."""

from pathlib import Path
import json
import re
import shlex
import shutil

from ..core import ledger
from ..core.ledger import append_many, executor_observation
from ..core.util import display_name, fail, short, short_reason
from ..port import runner
from .cloud import CloudAdapter, prepare_envelope
from .private_output import process_record, raw_excerpt, write_private


CLAUDE_REVIEW_DIR = '.agents/review/cloud'  # private: init excludes .agents/review/
CLAUDE_CLOUD_TIMEOUT = 180
CLAUDE_CLOUD_PROMPT_MAX = 100000  # one argv string; Linux refuses more than 128 KiB
GO_WORDS_MAX = 2000
SESSION_URL = 'https://claude.ai/code/'
SESSION_ID = r'(session_[A-Za-z0-9]{4,80})(?![A-Za-z0-9_-])'
SESSION_RES = (re.compile(re.escape(SESSION_URL) + SESSION_ID), re.compile(r'--teleport\s+' + SESSION_ID))
OSC_RE = re.compile(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')  # window titles and hyperlink targets
CURSOR_FORWARD_RE = re.compile(r'\x1b\[\d*C')  # drawn instead of spaces
ANSI_RE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|[ -/]*[0-~])')
AUTHORIZATION = '''

AUTHORIZATION from the user for this batch, in their exact words (JSON string): {go}
It covers the tasks {tasks} above and this one transfer: pushing this session's own claude/ branch to origin, whose
push URL is exactly {url}
The approved session branch is the claude/ branch this session was created on; record its actual name in
status.branch. It does not cover {main}, any other branch or remote, a force-push, a pull request, a merge, or a hook
or LFS transfer to any other endpoint. If one of these is needed, stop and report blocked.'''


def checkout_problem(root, main, base):
    """(top folder of the current checkout, why claude --cloud must not start from it or None)."""
    top = runner.run(['git', 'rev-parse', '--show-toplevel'])
    if top.returncode or not top.stdout.strip():
        return None, 'the current directory is not inside a Git checkout'
    here = top.stdout.strip()

    def common(folder):
        return Path(runner.git('rev-parse', '--path-format=absolute', '--git-common-dir', cwd=folder).strip()).resolve()

    if common(here) != common(str(root)):
        return here, 'the current directory belongs to another repository than the ledger ({})'.format(
            display_name(str(root)))
    branch = runner.git('symbolic-ref', '--quiet', '--short', 'HEAD', check=False, cwd=here).strip()
    if branch != main:
        return here, 'the current checkout is on {}, not on {}'.format(
            display_name(branch) if branch else 'a detached HEAD', display_name(main))
    head = runner.git('rev-parse', '--verify', 'HEAD^{commit}', cwd=here).strip()
    if head != base:
        return here, 'local {} is at {} but origin has {}; pull or push it first'.format(
            display_name(main), short(head), short(base))
    return here, None


def public_url(url):
    """The push URL without credentials: no user info in http(s), no password elsewhere, no query or fragment."""
    match = re.fullmatch(r'([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)([^?#]*)(?:[?#].*)?', url)
    if not match:
        return url  # scp-like (git@host:path) and local paths carry no password.
    scheme, authority, path = match.groups()
    user, at, host = authority.rpartition('@')
    if at and scheme.lower() not in ('http', 'https'):
        host = user.split(':', 1)[0] + '@' + host
    return scheme + '://' + host + path


def approved_push_url(root):
    """The one push URL of origin, credentials stripped; refuses none, several or a mirror."""
    result = runner.run(['git', 'remote', 'get-url', '--push', '--all', 'origin'], cwd=root)
    urls = [line for line in result.stdout.splitlines() if line.strip()] if not result.returncode else []
    if len(urls) != 1:
        fail('--submit needs an origin with exactly one push URL to authorize; found {}'.format(len(urls)))
    if runner.run(['git', 'config', '--type=bool', '--get', 'remote.origin.mirror'],
                  cwd=root).stdout.strip() == 'true':
        fail('--submit refuses an origin configured as a mirror')
    url = public_url(urls[0])
    if not url.isprintable() or any(ch.isspace() for ch in url):
        fail('--submit refuses an origin push URL with spaces or control characters')
    return url


def check_submit_request(a):
    if a.reprint:
        fail('--submit and --dry-run start a new envelope; they cannot be combined with --reprint')
    if a.branch:
        fail('claude --cloud names its own claude/ session branch; drop --branch with --submit or --dry-run')
    go = (a.go or '').strip()
    if a.submit and not a.dry_run and not go:
        fail('--submit needs --go "<the user\'s exact words authorizing this batch and its push>"')
    if len(go) > GO_WORDS_MAX or any(not ch.isprintable() and ch not in '\n\t' for ch in go):
        fail('--go must be printable text of at most {} characters'.format(GO_WORDS_MAX))
    return go or '<--go is missing: the user\'s exact words go here>'


def submit_envelope(root, a, ids):
    """cloud-envelope --submit / --dry-run; returns the exit code."""
    go = check_submit_request(a)
    envelope, rows, stamp = prepare_envelope(root, a, ids)
    base, main, batch = rows[0]['base'], rows[0]['main'], rows[0]['batch']
    folder, problem = checkout_problem(root, main, base)
    if problem:
        fail('claude --cloud starts from the pushed current branch, and {}; nothing recorded'.format(problem))
    url = approved_push_url(root)
    prompt = envelope + AUTHORIZATION.format(go=json.dumps(go, ensure_ascii=False), tasks=', '.join(ids), url=url,
                                             main=display_name(main))
    size = len(prompt.encode('utf-8'))
    if size > CLAUDE_CLOUD_PROMPT_MAX:
        fail('the prompt is {} bytes (max {})'.format(size, CLAUDE_CLOUD_PROMPT_MAX))
    if a.dry_run:
        print('would run in {} (under a pseudo-terminal): claude --cloud "<the prompt below>"\n'.format(folder))
        print(prompt)
        print('\nbase {} (origin {}); nothing recorded, nothing started'.format(short(base), display_name(main)))
        return 0
    if not shutil.which('claude'):
        fail('claude is not on PATH; install Claude Code and sign in; nothing recorded')
    saved, digest = write_private(root, CLAUDE_REVIEW_DIR, ids[0] + '.prompt.md', prompt)
    # One append: the assignments never exist without the receipt that a session is about to start.
    started = [dict(event='seen', id=tid, cloud_submit_started=ledger.now(), cloud_go=go, prompt=saved,
                    prompt_sha256=digest) for tid in ids]
    ledger.append_checked(root, rows + started, stamp)
    result = runner.run_pty(['claude', '--cloud', prompt], cwd=folder, timeout=CLAUDE_CLOUD_TIMEOUT)
    return record_session(root, ids, batch, result)


def terminal_text(output):
    """What a terminal shows, without escape sequences (good enough to read lines and URLs)."""
    text = CURSOR_FORWARD_RE.sub(' ', OSC_RE.sub('', output))
    return ANSI_RE.sub('', text).replace('\r\n', '\n').replace('\r', '\n')


def session_ids(text):
    return list(dict.fromkeys(found for pattern in SESSION_RES for found in pattern.findall(text)))


def record_session(root, ids, batch, result):
    """Save the raw output, record the one session id and URL on every task, print the next step."""
    text = terminal_text(result.stdout)
    output, digest = write_private(root, CLAUDE_REVIEW_DIR, ids[0] + '.submit.txt', process_record(result))
    found = session_ids(text)
    clean = len(found) == 1 and not result.returncode
    row = dict(event='seen', cloud_submit_exit=result.returncode, cloud_submit_output=output,
               cloud_submit_sha256=digest, cloud_submit_excerpt=raw_excerpt(text or result.stderr),
               observation=executor_observation(CloudAdapter.name, 'running' if clean else 'unknown'))
    if len(found) == 1:
        row.update(session_id=found[0], session_url=SESSION_URL + found[0])
    append_many(root, [dict(row, id=tid) for tid in ids])
    if clean:
        print('{}: started Claude Code session {}'.format(', '.join(ids), row['session_url']))
        print('Next, when the session has pushed its reports: xq.py cloud-collect --discover --batch {}'.format(
            shlex.quote(batch)))
        return 0
    reason = short_reason(result.stderr or text) or 'no output'
    print('PROBLEM {}: claude --cloud exited {} and printed {} (raw output {}): {}. {} Never submit these ids again: '
          'when no session exists, record finish --id <id> --status failed for each and use fresh ids'.format(
              ', '.join(ids), result.returncode,
              'session ' + row['session_url'] if len(found) == 1 else '{} session ids'.format(len(found) or 'no'),
              output, reason, 'Check {} for a session that may be running.'.format(SESSION_URL.rstrip('/'))))
    return 1
