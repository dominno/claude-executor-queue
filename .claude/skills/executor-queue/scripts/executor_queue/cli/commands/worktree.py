"""Create a task worktree, optionally with a cone sparse checkout; never remove existing state."""

import os
import sys

from ...core.brief import read_brief_text
from ...core.config import config
from ...core.ledger import repo_root
from ...core.repo import brief_path, resolve_commit
from ...core.state import valid_branch, valid_id
from ...core.util import fail
from ...core.worktree import task_worktree_target, worktree_sparse_dirs
from ...port import runner


def cmd_worktree(a):
    create_worktree(repo_root(), a.id, a.brief, a.base, a.full)
    return 0


def create_worktree(root, tid, brief_value, base_ref=None, full=False):
    """Create the task worktree (config worktree.dir/<id> on branch worktree.branch_prefix + <id>) and return its
    resolved path; an existing path or branch is refused, never reused or removed."""
    valid_id(tid)
    data = config(root)
    settings = data.get('worktree', {})
    brief, _ = brief_path(root, brief_value)
    text = read_brief_text(brief)
    path, branch = task_worktree_target(root, settings, tid)
    valid_branch(branch, root)
    if os.path.lexists(str(path)):
        fail('worktree path already exists: ' + str(path))
    path = path.resolve()
    if not runner.run(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/' + branch], cwd=root).returncode:
        fail('worktree branch already exists: ' + branch)
    base = resolve_commit(root, base_ref or data.get('main') or 'main')
    sparse = settings.get('sparse_base') is not None and not full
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
    return path
