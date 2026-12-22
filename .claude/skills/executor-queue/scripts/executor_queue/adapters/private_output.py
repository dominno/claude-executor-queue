"""Private copies of what a remote executor was sent and answered (ADAPTERS), under .agents/review/ (init excludes
it from Git)."""

import hashlib
import os

from ..core import paths


def write_private(root, folder, name, text):
    """Write text or bytes to <folder>/<name> (never through a symlink); (repo-relative path, sha256)."""
    directory = root / folder
    paths.safe_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    raw = text if isinstance(text, bytes) else text.encode('utf-8')
    with paths.safe_open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 'wb') as stream:
        stream.write(raw)
    return folder + '/' + name, hashlib.sha256(raw).hexdigest()


def process_record(result):
    """The full raw output of one external call, for a private file."""
    ended = getattr(result, 'ended', None)
    return 'exit: {}{}\n--- stdout\n{}\n--- stderr\n{}'.format(
        result.returncode, ' ({})'.format(ended) if ended else '', result.stdout, result.stderr)


def raw_excerpt(text, limit=500):
    """Printable excerpt of external output for the ledger (the full text is in the saved file)."""
    return ''.join(ch if ch.isprintable() or ch == '\n' else '?' for ch in text.strip())[:limit]
