"""Sparse worktree selection from brief text and the directories in a pinned Git tree (CORE)."""

from pathlib import Path, PurePosixPath
import re

from .brief import BRIEF_FIELD_RE, strip_brief_markup
from .paths import repo_relative
from .util import fail


def task_worktree_target(root, settings, tid):
    """(path, branch) of a new task worktree: config worktree.dir (default ../<repo>-worktrees) / <id> and
    worktree.branch_prefix (default codex/) + <id>. Nothing is checked or created here."""
    directory = Path(settings.get('dir', '../' + root.name + '-worktrees')).expanduser()
    return (root / directory) / tid, settings.get('branch_prefix', 'codex/') + tid


def worktree_relative_path(value):
    """Validate a repository-relative directory/file token before it reaches Git."""
    if (not repo_relative(value) or '\\' in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            '.git' in (part.casefold() for part in PurePosixPath(value).parts)):
        fail('worktree sparse paths must be repository-relative without traversal or .git: ' + repr(value))
    return PurePosixPath(value).as_posix()


def worktree_brief_paths(text):
    """Only backticked tokens on Files: lines; prose, comments and fenced examples contribute nothing."""
    tokens = []
    for line in strip_brief_markup(text).splitlines():
        field = BRIEF_FIELD_RE.match(line)
        if field and field.group(1).strip().casefold() == 'files':
            tokens.extend(re.findall(r'`([^`]+)`', field.group(2)))
    return tokens


def worktree_sparse_dirs(base_dirs, text, existing):
    """Sorted unique directories at the base; new file paths fall back to the nearest existing parent.

    Root files are already included by cone mode. Omitting '.' here avoids expanding the entire tree when
    a task adds a root notes file or a file in an entirely new top-level directory.
    """
    selected = set()
    for value in base_dirs:
        directory = worktree_relative_path(value)
        if directory in existing:
            selected.add(directory)
    for value in worktree_brief_paths(text):
        path = worktree_relative_path(value)
        wildcard = re.search(r'[*?\[{]', path)
        if wildcard:
            prefix = path[:wildcard.start()]
            path = prefix.rsplit('/', 1)[0] if '/' in prefix else '.'
        while path != '.' and path not in existing:
            path = PurePosixPath(path).parent.as_posix()
        if path != '.':
            selected.add(path)
    return sorted(selected)
