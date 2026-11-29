"""Create a task worktree, optionally with a cone sparse checkout; never remove existing state."""

import os
from pathlib import Path
import sys

from ...core.brief import read_brief_text
from ...core.config import config
from ...core.ledger import repo_root
from ...core.repo import brief_path, resolve_commit
from ...core.state import valid_branch, valid_id
from ...core.util import fail
from ...core.worktree import worktree_sparse_dirs
from ...port import runner


def cmd_worktree(a):
    valid_id(a.id)
    root = repo_root()
    data = config(root)
    settings = data.get('worktree', {})
    brief, _ = brief_path(root, a.brief)
    text = read_brief_text(brief)
    branch = settings.get('branch_prefix', 'codex/') + a.id
    valid_branch(branch, root)
    directory = Path(settings.get('dir', '../' + root.name + '-worktrees')).expanduser()
    path = (root / directory) / a.id
    if os.path.lexists(str(path)):
        fail('worktree path already exists: ' + str(path))
    path = path.resolve()
    if not runner.run(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/' + branch], cwd=root).returncode:
        fail('worktree branch already exists: ' + branch)
    base = resolve_commit(root, a.base or data.get('main') or 'main')
    sparse = settings.get('sparse_base') is not None and not a.full
    directories = []
    if sparse:
        existing = {'.'} | set(runner.git('ls-tree', '-r', '-d', '--name-only', '-z', base, cwd=root).split('\0'))
        directories = worktree_sparse_dirs(settings['sparse_base'], text, existing)
    runner.worktree_git(root, 'worktree', 'add', '--no-checkout', '-b', branch, str(path), base, timeout=600)
    try:
        if sparse:
            runner.worktree_git(path, 'sparse-checkout', 'set', '--cone', '--', *directories, timeout=600)
        else:
            # A sparse primary checkout can pass its configuration to a new worktree.
            runner.worktree_git(path, 'sparse-checkout', 'disable', timeout=600)
        runner.worktree_git(path, 'checkout', timeout=600)
    except SystemExit:
        print('worktree creation incomplete; preserved path {} and branch {} for inspection'.format(path, branch),
              file=sys.stderr)
        raise
    print('created worktree: ' + str(path))
    selection = (', '.join(directories) or '(root files only)') if sparse else 'none (full checkout)'
    print('sparse directories: ' + selection)
    return 0
