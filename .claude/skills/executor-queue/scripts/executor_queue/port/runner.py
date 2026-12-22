"""The process runner (PORT): the one place every external process starts, Git helpers for executor worktrees
and the live executor process count."""

import collections
import json
import os
from pathlib import Path
import queue
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time

from ..core import paths, util
from ..core.capacity import parse_meminfo, parse_swapusage, parse_vm_stat
from ..core.util import display_name, fail, LOCAL_EXECUTOR_LIMITS, short_reason
from .adapter import ADAPTERS


GIT_NETWORK_TIMEOUT = 300


# --- PORT: process runner -----------------------------------------------------------------------------------------

# Every external process (git, the Codex companion, agy-bridge, ps/PowerShell) starts through run(), run_input(),
# run_bytes(), run_lines() (react to output as it arrives), run_pty() (a program that needs a terminal) or, for a
# bounded streaming read, open_process(): the place tests stub to fake a process.

def process_env(argv, env):
    if argv and argv[0] == 'git':
        # Read-only status/diff in a worktree must not take the index lock the lead may hold.
        return dict(os.environ if env is None else env, GIT_OPTIONAL_LOCKS='0')
    return env


def captured_text(value):
    """Partial output a TimeoutExpired carries (bytes even in text mode on POSIX) as text."""
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    return value or ''


def timed_out(argv, exc):
    """Exit 1 for a timeout, keeping whatever the process printed before it was killed."""
    stderr = captured_text(exc.stderr)
    return subprocess.CompletedProcess(argv, 1, captured_text(exc.stdout),
                                       stderr + ('\n' if stderr else '') + str(exc))


def run(argv, cwd=None, timeout=30, env=None, stdin_null=False, input=None):
    """Run to completion and capture text output; a start failure or timeout is exit 1 with the error as stderr (a
    timeout keeps the partial output). stdin_null gives the process an empty stdin instead of xq's own; input passes text
    on stdin."""
    env = process_env(argv, env)
    if input is not None:
        return run_input(argv, input.encode('utf-8'), cwd=cwd, timeout=timeout, env=env)
    options = {'stdin': subprocess.DEVNULL} if stdin_null else {}
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=timeout, env=env, **options)
    except subprocess.TimeoutExpired as exc:
        return timed_out(argv, exc)
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 1, '', str(exc))


def run_input(argv, data, cwd=None, timeout=30, env=None):
    """run() with these exact bytes as stdin (no newline translation); output is decoded as UTF-8 text."""
    env = process_env(argv, env)
    # stdin comes from a temporary file, not a pipe: on macOS select() reports a pipe writable with less than PIPE_BUF free,
    # so communicate()'s atomic write blocks while the child blocks on a full stdout pipe -- a deadlock no timeout ends
    # (xq gate-commit hung 35 min in git cat-file with ~100 KB of heads on stdin).
    try:
        with tempfile.TemporaryFile() as stdin:
            stdin.write(data)
            stdin.seek(0)
            result = subprocess.run(argv, cwd=cwd, stdin=stdin, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        return timed_out(argv, exc)
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 1, '', str(exc))
    return subprocess.CompletedProcess(argv, result.returncode, captured_text(result.stdout),
                                       captured_text(result.stderr))


def run_bytes(argv, cwd=None, timeout=30, env=None):
    """Capture stdout as exact bytes with an empty stdin; stderr stays text, including on start/timeout errors."""
    try:
        result = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, env=process_env(argv, env))
    except subprocess.TimeoutExpired as exc:
        stderr = captured_text(exc.stderr)
        return subprocess.CompletedProcess(argv, 1, exc.stdout or b'',
                                           stderr + ('\n' if stderr else '') + str(exc))
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 1, b'', str(exc))
    return subprocess.CompletedProcess(argv, result.returncode, result.stdout, captured_text(result.stderr))


def open_process(argv, cwd=None, env=None):
    """Start a process whose binary stdout the caller streams (stderr discarded); raises OSError."""
    return subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=process_env(argv, env))


# ended: 'exit' (the process finished), 'stopped' (on_line asked for it) or 'timeout'.
StreamResult = collections.namedtuple('StreamResult', 'returncode stdout stderr ended')


def stop_process(process):
    """End this one child (terminate, then kill); never a process group or anything looked up by name."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def queue_lines(stream, lines):
    for line in iter(stream.readline, b''):
        lines.put(line)
    lines.put(None)


def run_lines(argv, on_line, cwd=None, timeout=30, env=None):
    """Run with an empty stdin and hand every stdout line to on_line as it arrives, until the process exits, on_line
    returns True or timeout seconds passed; then end the child and return everything it printed. A start failure is
    exit 1 with the error as stderr."""
    deadline = time.monotonic() + timeout
    seen, lines, ended = [], queue.Queue(), 'exit'
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(argv, cwd=cwd, env=process_env(argv, env), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=errors)
        except OSError as exc:
            return StreamResult(1, '', str(exc), 'exit')
        # A thread reads the pipe: select() does not work on pipes on Windows.
        reader = threading.Thread(target=queue_lines, args=(process.stdout, lines), daemon=True)
        reader.start()
        try:
            while True:
                try:
                    line = lines.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    ended = 'timeout'
                    break
                if line is None:
                    break
                seen.append(line)
                if on_line(captured_text(line)):
                    ended = 'stopped'
                    break
            if ended == 'exit':
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    ended = 'timeout'
        finally:
            stop_process(process)
        reader.join(timeout=2)  # A grandchild may still hold the pipe; the daemon thread never blocks xq.
        while not lines.empty():
            seen.append(lines.get() or b'')
        errors.seek(0)
        return StreamResult(process.returncode, captured_text(b''.join(seen)), captured_text(errors.read()), ended)


def own_terminal():
    """In the child, after setsid: make its stdin (the pseudo-terminal) the controlling terminal."""
    import fcntl
    import termios
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def read_terminal(process, master, deadline):
    """Everything the process writes to the pseudo-terminal until it exits; (bytes, timed out)."""
    import select
    chunks = []
    while True:
        exited = process.poll() is not None  # Before the read: output written before the exit is still collected.
        ready = select.select([master], [], [], 0 if exited else 0.2)[0]
        if ready:
            try:
                data = os.read(master, 65536)
            except OSError:  # EIO: the terminal was hung up.
                data = b''
            if data:
                chunks.append(data)
            elif not exited:
                time.sleep(0.05)
            else:
                return b''.join(chunks), False
        elif exited:
            return b''.join(chunks), False
        if time.monotonic() >= deadline:
            return b''.join(chunks), True


def run_pty(argv, cwd=None, timeout=30, env=None):
    """run() for a program that insists on an interactive terminal: stdin, stdout and stderr are a wide
    pseudo-terminal nobody types into. The output (escape sequences included) is stdout; a timeout or start failure
    is exit 1 with the reason as stderr. POSIX only."""
    if util.WINDOWS:
        return subprocess.CompletedProcess(argv, 1, '', 'a pseudo-terminal is not available on Windows')
    import fcntl
    import pty
    import struct
    import termios
    env = dict(os.environ if env is None else env)
    env.setdefault('TERM', 'xterm-256color')
    try:
        master, slave = pty.openpty()
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 1, '', str(exc))
    process = None
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 50, 500, 0, 0))  # Wide: URLs must not wrap.
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                                   start_new_session=True, preexec_fn=own_terminal)
        output, late = read_terminal(process, master, time.monotonic() + timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(argv, 1, '', str(exc))
    finally:
        # The terminal goes first: on macOS an exiting child waits until its unread output is gone.
        os.close(slave)
        os.close(master)
        if process is not None:
            stop_process(process)
    return subprocess.CompletedProcess(argv, 1 if late else process.returncode, captured_text(output),
                                       'timed out after {:g} s'.format(timeout) if late else '')


def spawn_detached(argv, log_path, cwd=None, env=None):
    """Start argv in a new session with stdin closed and stdout/stderr appended to log_path (created 0600, never
    through a symlink); returns the pid. The caller observes the process later (live process scan, its artifacts)."""
    fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
                                   start_new_session=True, close_fds=True)
    finally:
        os.close(fd)
    process.returncode = 0  # never waited for here: keeps the interpreter from warning about a running child
    return process.pid


def git(*args, check=True, cwd=None):
    network = args and args[0] in ('fetch', 'ls-remote')
    r = run(['git', *args], cwd=cwd, timeout=GIT_NETWORK_TIMEOUT if network else 30,
            env=dict(os.environ, GIT_TERMINAL_PROMPT='0'))
    if check and r.returncode:
        fail('git {} failed: {}'.format(' '.join(args), r.stderr.strip()))
    return r.stdout


# Executor worktrees are untrusted: their config.worktree (extensions.worktreeConfig) may name an fsmonitor
# hook or hooksPath that a plain `git status` would run, or relax stat checks so an edited file looks clean.
# Command-line -c overrides every config file.
WORKTREE_GIT_CONFIG = ('-c', 'core.fsmonitor=false', '-c', 'core.untrackedCache=false',
                       '-c', 'core.trustctime=true', '-c', 'core.checkStat=default', '-c', 'core.ignoreStat=false',
                       '-c', 'core.splitIndex=false') + (
    () if util.WINDOWS else ('-c', 'core.hooksPath=' + os.devnull))


def worktree_env(index=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    env.pop('GIT_INDEX_FILE', None)
    if index:
        env['GIT_INDEX_FILE'] = index
    return env


def worktree_git(checkout, *args, check=True, index=None, config=(), timeout=30):
    """git with cwd=checkout (an executor worktree) and fsmonitor/untracked-cache/hooks disabled.

    index names a scratch index file (GIT_INDEX_FILE); config adds -c pairs after WORKTREE_GIT_CONFIG.
    """
    r = run(['git', *WORKTREE_GIT_CONFIG, *config, *args], cwd=checkout, env=worktree_env(index), timeout=timeout)
    if check and r.returncode:
        fail('git {} failed in {}: {}'.format(' '.join(args), display_name(str(checkout))[:200],
                                              r.stderr.strip()))
    return r.stdout


def process_rows(with_pid=False):
    """Return (executable name, command line) pairs, or (pid, name, command line) with_pid; never
    inspect environments."""
    if util.WINDOWS:
        result = run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                      'Get-CimInstance Win32_Process | Select-Object {}Name,CommandLine | ConvertTo-Json '
                      '-Compress'.format('ProcessId,' if with_pid else '')])
        if result.returncode:
            raise OSError('cannot read live processes: ' + result.stderr.strip())
        rows = json.loads(result.stdout or '[]')
        if isinstance(rows, dict):
            rows = [rows]
        if with_pid:
            return [(row.get('ProcessId'), row['Name'], row.get('CommandLine') or '') for row in rows]
        return [(row['Name'], row.get('CommandLine') or '') for row in rows]
    # ucomm is the accounting basename on BSD/macOS and procps; comm can be a
    # truncated path on macOS. argv[0] from args is preferred when it matches.
    columns = ('pid=,' if with_pid else '') + 'stat=,ucomm=,args='
    result = run(['ps', '-axww', '-o', columns], env=dict(os.environ, LC_ALL='C'))
    if result.returncode:
        raise OSError('cannot read live processes: ' + result.stderr.strip())
    rows = []
    for line in result.stdout.splitlines():
        if with_pid:
            pid, _, line = line.strip().partition(' ')
        fields = line.strip().split(None, 2)
        # Zombie (Z), dead (X) and exiting (E, macOS) processes hold no executor slot.
        if len(fields) == 3 and not any(flag in fields[0] for flag in 'ZXE'):
            rows.append((int(pid) if pid.isdigit() else None, fields[1], fields[2]) if with_pid
                        else (fields[1], fields[2]))
    return rows


# Executable names a live process may run under (each adapter's live_process() classifies them).
PROCESS_NAMES = ('codex', 'agy', 'node', 'nodejs')


def process_name(value):
    name = value.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return name[:-4] if name.endswith('.exe') else name


def interesting_process(name):
    return name in PROCESS_NAMES or re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?|py', name) is not None


def process_sample(pid, command):
    """(pid, first three argv words) for a refusal line; argv is untrusted and may hold secrets."""
    words = []
    for word in command.split()[:3]:
        words.append(short_reason(redact_secrets(word), 60))
    return pid, ' '.join(words)


def redact_secrets(text):
    """Share process_sample's conservative redaction with diagnostic lines; redact before truncating."""
    pattern = r'(?i)(token|secret|passw|api[_-]?key|auth|bearer\s|sk-[\w-]{12,}|gh[pousr]_[\w]{12,}|xox[baprs]-[\w-]+|AKIA[0-9A-Z]{16})'
    return '\n'.join('<redacted>' if re.search(pattern, line) or '=' in line else line
                     for line in text.splitlines())


def failure_log_tail(path):
    """Last 20 lines from a regular log, or None; never follow symlinks or block on special files."""
    try:
        path = Path(path)
        if path.name.startswith('.env'):
            return None
        with paths.safe_open(path, os.O_RDONLY, 'r', encoding='utf-8', errors='replace') as stream:
            tail = []
            for line in stream:
                tail.append(line)
                if len(tail) > 20:
                    del tail[0]
            return ''.join(tail).strip() or None
    except (OSError, ValueError, TypeError, SystemExit):
        return None


def failed_log_summary(*, code=None, phase='failed', logs=(), stderr=''):
    """Failure metadata plus a redacted diagnostic tail, capped at 2,000 characters, keeping the final error."""
    heading = 'exit code {}'.format(code) if type(code) is int else 'phase ' + redact_secrets(str(phase or 'failed'))[:200]
    tail = next((text for text in map(failure_log_tail, logs) if text), None)
    if tail is None:
        tail = '\n'.join(stderr.splitlines()[-20:]).strip()
    if not tail:
        reason = redact_secrets(', '.join(map(str, logs)) or 'no log path or stderr recorded')
        return heading + '\nlog unavailable: ' + reason[:1982 - len(heading)]
    tail = redact_secrets(tail)
    return heading + '\n' + tail[-(1999 - len(heading)):]


def live_process_counts(samples=None):
    """Conservative global count, including wrappers; see references/codex.md.

    samples (dict), when given, receives per executor up to 5 (pid, sanitized argv words) of counted processes.
    """
    counts = dict.fromkeys(LOCAL_EXECUTOR_LIMITS, 0)
    rows = process_rows(with_pid=True) if samples is not None else [(None,) + row for row in process_rows()]
    for pid, comm, command in rows:
        before = dict(counts)
        # ps command lines aren't shell programs. Tokenize only to recognize
        # exact executable/script names, never execute or substring-match them.
        try:
            tokens = shlex.split(command, posix=not util.WINDOWS)
        except ValueError:
            tokens = command.split()
        tokens = [token.strip('"').replace('\\', '/').rsplit('/', 1)[-1] for token in tokens]
        # Prefer argv[0]; fall back to the accounting name (Windows Name, POSIX ucomm).
        name = next((n for n in (process_name(tokens[0]) if tokens else '', process_name(comm))
                     if interesting_process(n)), '')
        # Each name belongs to at most one executor, so at most one adapter counts a process.
        executor = next((ex for ex in counts if ADAPTERS[ex].live_process(name, tokens)), None)
        if executor is not None:
            counts[executor] += 1
        if samples is not None:
            for executor in counts:
                if counts[executor] > before[executor] and len(samples.setdefault(executor, [])) < 5:
                    samples[executor].append(process_sample(pid, command))
    return counts


def memory_readings():
    """{'swap_used_gb', 'available_gb'} in GiB for the memory admission keys; None on an unsupported platform.

    macOS: `sysctl -n vm.swapusage` (used swap) and `vm_stat` ((free + inactive + speculative) pages x page size);
    Linux: /proc/meminfo (MemAvailable, SwapTotal - SwapFree). A failed probe raises OSError or ValueError.
    """
    if sys.platform == 'darwin':
        readings = []
        for argv in (['sysctl', '-n', 'vm.swapusage'], ['vm_stat']):
            result = run(argv, env=dict(os.environ, LC_ALL='C'))
            if result.returncode:
                raise OSError('{} failed: {}'.format(argv[0], short_reason(result.stderr) or 'exit {}'.format(
                    result.returncode)))
            readings.append(result.stdout)
        return dict(swap_used_gb=parse_swapusage(readings[0]), available_gb=parse_vm_stat(readings[1]))
    if sys.platform.startswith('linux'):
        with open('/proc/meminfo', encoding='ascii', errors='replace') as stream:
            return parse_meminfo(stream.read())
    return None
