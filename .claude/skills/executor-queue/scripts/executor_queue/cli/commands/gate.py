"""Offline pre-commit gate: an incoming merge head needs a current pass verdict."""

import shlex
import sys

from ...core import ledger
from ...core.util import display_name, fail, SHA_RE, short
from ...port import runner
from ...port.adapter import adapter_for


def gate_reachable(start, edges):
    """Reachable commits, including start, without recursion on long histories."""
    seen, pending = set(), [start]
    while pending:
        commit = pending.pop()
        if commit not in seen:
            seen.add(commit)
            pending.extend(edges.get(commit, ()))
    return seen


def gate_history(root, heads):
    """Read trees and parent/child edges in one query, ignoring pruned ledger heads."""
    # Query only candidate SHAs on stdin, independent of object-store size and
    # command-line limits. Missing objects produce '<sha> missing', not a bare SHA.
    objects = runner.run(['git', 'cat-file', '--batch-check=%(objectname)'], cwd=root,
                         input='\n'.join(sorted(heads)) + '\n')
    if objects.returncode:
        fail('git cat-file failed: {}'.format(objects.stderr.strip()))
    known = heads.intersection(objects.stdout.splitlines())
    output = runner.git('log', '--ignore-missing', '--format=%H %T %P', *sorted(known), '--', cwd=root)
    trees, parents, children = {}, {}, {}
    for line in output.splitlines():
        commit, tree, *before = line.split()
        trees[commit], parents[commit] = tree, before
        for parent in before:
            children.setdefault(parent, []).append(commit)
    return trees, parents, children


def gate_status_pass(root, head, tasks, parents):
    """Ask each adapter once about the unique extra commits for its passed heads."""
    incoming = gate_reachable(head, parents)
    candidates = {}
    for task in tasks:
        if task.get('verified_head') in incoming:
            candidates.setdefault(adapter_for(task.get('executor')), set()).add(task['verified_head'])
    for adapter, heads in candidates.items():
        ranges = [incoming - gate_reachable(verified, parents) for verified in heads]
        extra = set().union(*ranges)
        remaining, _ = adapter.split_status_commits(root, [(head, [(c, '') for c in sorted(extra)])])
        unreviewed = {commit for _, commits in remaining for commit, _ in commits}
        if any(not (commits & unreviewed) for commits in ranges):
            return True
    return False


def gate_has_pass(root, head, tasks):
    passed = [t for t in tasks.values() if t.get('verdict') == 'pass']
    verified = {t.get('verified_head') for t in passed if isinstance(t.get('verified_head'), str) and
                len(t['verified_head']) in (40, 64) and SHA_RE.fullmatch(t['verified_head'])}
    if head in verified:
        return True
    if not verified:
        return False
    trees, parents, children = gate_history(root, verified | {head})
    descendants = gate_reachable(head, children)
    if any(trees.get(commit) == trees[head] for commit in verified & descendants):
        return True
    return gate_status_pass(root, head, passed, parents)


def gate_refusal(head, tasks):
    matching = {tid: task for tid, task in tasks.items() if head in (task.get('head'), task.get('verified_head'))}
    listing = ', '.join('{}={}'.format(display_name(tid), display_name(str(task.get('verdict') or 'none')))
                        for tid, task in sorted(matching.items())) or 'no matching task'
    tid = shlex.quote(sorted(matching)[0]) if matching else '<id>'
    print('xq: gate-commit refused: MERGE_HEAD {} has no matching pass verdict; {}; next: '
          'xq.py verify --id {} --by <reader> --verdict pass --evidence "<checks>" --head {}'.format(
              short(head), listing, tid, head), file=sys.stderr)
    return 1


def cmd_gate_commit(a):
    # MERGE_HEAD belongs to the current checkout, while the ledger is shared with
    # the primary checkout. Do not resolve queue config or create state for ordinary commits.
    merge = runner.run(['git', 'rev-parse', '-q', '--verify', 'MERGE_HEAD'])
    if merge.returncode:
        return 0
    head = merge.stdout.strip()
    if a.allow is not None and not a.allow.strip():
        fail('gate-commit --allow reason must be nonempty')
    root = ledger.repo_root()
    if a.allow is not None:
        ledger.append(root, dict(event='override', id='gate-commit', command='gate-commit',
                                 head=head, reason=a.allow))
        return 0
    tasks = ledger.state(root)
    if gate_has_pass(root, head, tasks):
        return 0
    return gate_refusal(head, tasks)
