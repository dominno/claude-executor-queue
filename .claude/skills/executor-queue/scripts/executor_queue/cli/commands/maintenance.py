"""Conservative, receipted worktree cleanup. No shell, force removal, branch deletion or network."""

import json
import os
from pathlib import Path
import shlex
import stat
import time

from ...adapters.codex_worktree import (same_repository, scratch_index, worktree_filter_overrides,
                                        worktree_status)
from ...core import capacity, ledger, paths
from ...core.config import config
from ...core.repo import known_main, same_worktree
from ...core.util import display_name, fail
from ...port import runner


def prune_clock():
    return time.time()


def disk_pressure(root, data):
    readings = capacity.resource_readings(root)
    return any(readings[volume + '_free_gb'] < data.get('min_free_gb', 5) for volume in ('repo', 'temp'))


def prune_worktrees(root):
    """NUL porcelain preserves paths with spaces, newlines and Git quote characters."""
    text = runner.git('worktree', 'list', '--porcelain', '-z', cwd=root)
    rows = []
    for record in text.split('\0\0'):
        fields = dict(field.partition(' ')[::2] for field in record.split('\0') if field)
        if 'worktree' in fields:
            rows.append(fields)
    if not rows:
        fail('prune: cannot determine primary checkout')
    return rows


def prune_main(root, data, rows):
    main = known_main(root)
    if not main and 'main' not in data:
        main = rows[0].get('branch', '')
        main = main[len('refs/heads/'):] if main.startswith('refs/heads/') else None
    if not main:
        fail('prune: cannot determine integration branch; set config main or origin/HEAD')
    return runner.git('rev-parse', '--verify', 'refs/heads/' + main + '^{commit}', cwd=root).strip()


def prune_keeps(root, settings):
    """One absolute or primary-checkout-relative worktree path per line; blank lines and # comments ignored."""
    name = settings.get('keep_file')
    if not name:
        return []
    with paths.safe_open(root / name, os.O_RDONLY, 'r', encoding='utf-8') as stream:
        lines = stream.read().splitlines()
    return [(root / line.strip()).resolve() for line in lines if line.strip() and not line.lstrip().startswith('#')]


def prune_cwds():
    """Any failed or partial host probe is unknown, never proof that a worktree is idle."""
    result = runner.run(['lsof', '-nP', '-a', '-d', 'cwd', '-Fn'])
    names = [line[1:] for line in result.stdout.splitlines() if line.startswith('n')]
    if result.returncode or result.stderr.strip() or not names or any(not os.path.isabs(n) for n in names):
        raise OSError('lsof cwd probe unavailable or incomplete')
    if any('\\' in name for name in names):
        raise OSError('lsof cwd probe contains an escaped or ambiguous path')
    return [Path(name).resolve() for name in names]


def inside_prune_tree(path, tree):
    try:
        Path(path).resolve().relative_to(tree)
        return True
    except ValueError:
        return False


def prune_activity(checkout):
    """Creation plus tracked, untracked and ignored file mtimes, excluding Git metadata."""
    stamp = checkout.stat()
    gitdir = Path(runner.worktree_git(checkout, 'rev-parse', '--absolute-git-dir').strip())
    # Keep the registration's birthtime as a creation guard even if checkout times are backdated.
    # Its ctime is not a creation fallback: an index replacement changes that too.
    created = max(getattr(stamp, 'st_birthtime', stamp.st_ctime), getattr(gitdir.stat(), 'st_birthtime', 0))
    latest = created
    # Include ignored output: even non-forced worktree removal would delete it.
    # Git supplies NUL-separated work paths without descending through symlinks.
    files = runner.worktree_git(checkout, 'ls-files', '--cached', '--others', '--exclude-standard', '-z')
    files += runner.worktree_git(checkout, 'ls-files', '--others', '--ignored', '--exclude-standard', '-z')
    for name in files.split('\0'):
        if name:
            try:
                stamp = (checkout / name).lstat()
            except FileNotFoundError:
                continue  # Deleted tracked paths are handled by the subsequent cleanliness check.
            if not stat.S_ISDIR(stamp.st_mode):
                latest = max(latest, stamp.st_mtime)
    return created, latest


def prune_task_guard(checkout, tasks):
    assigned = [t for t in tasks if same_worktree(t.get('worktree'), str(checkout))]
    if any(t.get('status') in ('running', 'queued') for t in assigned):
        return assigned, 'active task assigned in worktree'
    if any(not t.get('closed') and t.get('verdict') != 'pass' for t in assigned):
        return assigned, 'unverified task assigned in worktree'
    return assigned, None


def prune_clean(checkout):
    """Check both the real index and a fresh HEAD index (hidden edits cannot pass)."""
    overrides = worktree_filter_overrides(checkout)
    _, tracked, untracked, truncated, _ = worktree_status(checkout, config=overrides)
    if tracked or untracked or truncated:
        return 'non-ignored changes or untracked files'
    with scratch_index(checkout) as index:
        _, tracked, untracked, truncated, _ = worktree_status(checkout, index=index, config=overrides)
        if tracked or untracked or truncated:
            return 'non-ignored changes or untracked files (fresh index)'
    return None


def prune_idle_guard(root, checkout, main, hours):
    head = runner.worktree_git(checkout, 'rev-parse', '--verify', 'HEAD^{commit}').strip()
    if runner.run(['git', 'merge-base', '--is-ancestor', head, main], cwd=root).returncode:
        return 'HEAD is not an ancestor of main'
    if hours:
        created, modified = prune_activity(checkout)
        if prune_clock() - max(created, modified) < hours * 3600:
            return 'creation or modification is below {:.2f} idle hours'.format(hours)
    return prune_clean(checkout)


def prune_decision(root, row, rows, main, tasks, settings, keeps, pressure, idle, protected):
    checkout = Path(row['worktree'])
    if same_worktree(str(checkout), rows[0]['worktree']) or same_worktree(str(checkout), str(root)):
        return 'primary checkout'
    if 'locked' in row or 'prunable' in row:
        return 'locked or missing worktree'
    paths.safe_path(checkout)
    checkout = checkout.resolve(strict=True)
    if any(inside_prune_tree(p, checkout) for p in protected):
        return 'protected cwd, launch worktree or receipt directory'
    if any(inside_prune_tree(r['worktree'], checkout) for r in rows if r is not row):
        return 'contains another registered worktree'
    if checkout in keeps:
        return 'keep list'
    same_repository(root, checkout)
    assigned, refusal = prune_task_guard(checkout, tasks)
    if refusal:
        return refusal
    hours = idle if idle is not None else settings.get('idle_hours', 12)
    if pressure and assigned and all(t.get('merged') for t in assigned):
        hours = min(hours, settings.get('pressure_idle_hours', 1))
    refusal = prune_idle_guard(root, checkout, main, hours)
    if refusal:
        return refusal
    command = settings.get('keep_if_command')
    if command:
        argv = shlex.split(command) if isinstance(command, str) else list(command)
        if runner.run(argv + [str(checkout)], cwd=root).returncode:
            return 'keep_if_command returned non-zero or could not run'
        refusal = prune_idle_guard(root, checkout, main, hours)
        if refusal:
            return refusal
    if any(inside_prune_tree(cwd, checkout) for cwd in prune_cwds()):
        return 'process cwd inside worktree'
    return None


def prune_remove(root, row, entry, receipt, path):
    """The receipt must record the attempt before Git can remove anything."""
    entry['decision'] = 'removal pending'
    if not any(item is entry for item in receipt['worktrees']):
        receipt['worktrees'].append(entry)
    write_prune_receipt(path, receipt)
    result = runner.run(['git', *runner.WORKTREE_GIT_CONFIG, 'worktree', 'remove', '--',
                         row['worktree']], cwd=root, timeout=300)
    entry.update(decision='error' if result.returncode else 'removed',
                 reason='git worktree remove refused' if result.returncode else 'all safety rules pass')
    return result.returncode == 0


def write_prune_receipt(path, receipt, initial=False):
    """Reserve and fsync the plan before any deletion; replace atomically after each attempt."""
    target = path if initial else path.with_suffix('.tmp')
    with paths.safe_open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 'w', encoding='utf-8') as stream:
        json.dump(receipt, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    if not initial:
        os.replace(str(target), str(path))


def start_prune_receipt(root, settings, main, execute, pressure):
    directory = root / settings.get('receipt_dir', '.agents/review/prune')
    paths.safe_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + os.urandom(16).hex() + '.json')
    receipt = dict(schema_version=1, timestamp=ledger.now(), execute=execute, pressure=pressure,
                   main=main, worktrees=[])
    write_prune_receipt(path, receipt, initial=True)
    return path, receipt


def prune_entry(root, row, rows, main, tasks, settings, pressure, idle, protected, merged_only=False):
    entry = dict(path=row['worktree'], head=row.get('HEAD'), branch=row.get('branch'))
    try:
        keeps = prune_keeps(root, settings)
        reason = prune_decision(root, row, rows, main, tasks, settings, keeps, pressure, idle, protected)
        if not reason and merged_only and any(not t.get('merged') and not t.get('closed') and
                                             same_worktree(t.get('worktree'), row['worktree']) for t in tasks):
            reason = 'other open task assigned in worktree'
        entry.update(decision='keep' if reason else 'would remove', reason=reason or 'all safety rules pass')
    except (OSError, ValueError, RuntimeError, SystemExit) as exc:
        entry.update(decision='keep', reason='safety check unavailable: ' + str(exc))
    return entry


def stuck_tasks(root, tasks, data, rows=None, main=None):
    """Open tasks at registered HEADs in main older than 48h; batched reads, no per-task Git probes.

    This is a reminder, never evidence that a worktree is safe to remove. A missing Git probe yields no claim.
    """
    candidates = [t for t in tasks if not t.get('closed') and not t.get('merged') and not t.get('imported')
                  and t.get('worktree')]
    if not candidates:
        return []
    try:
        rows = prune_worktrees(root) if rows is None else rows
        main = prune_main(root, data, rows) if main is None else main
        heads = {str(Path(r['worktree']).resolve()): r.get('HEAD') for r in rows
                 if 'prunable' not in r}
        wanted = set(heads.values())
        history = runner.git('rev-list', '--timestamp', main, '--', cwd=root)
        cutoff, old = prune_clock() - 48 * 3600, set()
        for line in history.splitlines():
            stamp, sha = line.split()
            if sha in wanted and int(stamp) < cutoff:
                old.add(sha)
        return sorted(t['id'] for t in candidates if heads.get(str(Path(t['worktree']).resolve())) in old)
    except (OSError, ValueError, RuntimeError, SystemExit):
        return []


def unchanged_prune_receipt(directory, plan):
    """Reuse the latest receipt when its decisions and execution context match; never touch its timestamp."""
    paths.safe_path(directory)
    latest = max(directory.glob('*.json'), key=lambda p: (p.lstat().st_mtime_ns, p.name), default=None)
    if latest is None:
        return None
    try:
        with paths.safe_open(latest, os.O_RDONLY, 'r', encoding='utf-8') as stream:
            previous = json.load(stream)
        if isinstance(previous, dict) and all(previous.get(key) == value for key, value in plan.items()):
            return latest
    except (OSError, ValueError):
        pass  # An unreadable or partial receipt cannot prove that the plan is unchanged.
    return None


def salvage_merged_entry(root, row, rows, main, tasks, settings, protected, entry):
    command = settings.get('salvage_command')
    if not command or not entry['reason'].startswith('keep_if_command returned'):
        return entry
    if any(not t.get('merged') and not t.get('closed') and
           same_worktree(t.get('worktree'), row['worktree']) for t in tasks):
        entry['reason'] = 'other open task assigned in worktree'
        return entry
    argv = shlex.split(command) if isinstance(command, str) else list(command)
    result = runner.run(argv + [row['worktree']], cwd=root, timeout=30, stdin_null=True)
    salvage = dict(command=argv, returncode=result.returncode)
    if result.returncode:
        entry.update(reason='salvage_command returned non-zero or could not run: ' +
                     result.stderr.strip()[:500])
    else:
        rows = prune_worktrees(root)
        row = next(r for r in rows if same_worktree(r['worktree'], entry['path']))
        entry = prune_entry(root, row, rows, main, tasks, settings,
                            False, 0, protected, merged_only=True)
    entry['salvage'] = salvage
    return entry


def prune_merged_worktree(root, task):
    """Best-effort cleanup after the merge event is durable; the caller holds the ledger lock."""
    entry, path = {}, None
    try:
        data = config(root)
        settings = data.get('prune', {})
        if not settings.get('on_merge', True):
            return
        if not task.get('worktree'):
            raise ValueError('task has no recorded worktree')
        rows = prune_worktrees(root)
        row = next((r for r in rows if same_worktree(r['worktree'], task['worktree'])), None)
        if row is None:
            raise ValueError('task worktree is not registered')
        main = prune_main(root, data, rows)
        path, receipt = start_prune_receipt(root, settings, main, True, False)
        protected = (Path.cwd(), path.parent)
        entry = prune_entry(root, row, rows, main, list(ledger.state(root).values()), settings,
                            False, 0, protected, merged_only=True)
        entry = salvage_merged_entry(root, row, rows, main, list(ledger.state(root).values()),
                                     settings, protected, entry)
        if entry['decision'] == 'would remove':
            prune_remove(root, row, entry, receipt, path)
        else:
            receipt['worktrees'].append(entry)
        write_prune_receipt(path, receipt)
    except (Exception, SystemExit) as exc:
        # A final receipt update can fail after Git has already removed the tree.
        if entry.get('decision') == 'removed':
            print('WARN worktree receipt update failed: ' + display_name(str(exc)))
        else:
            entry['reason'] = 'cleanup unavailable: ' + str(exc)
    if entry.get('decision') == 'removed':
        print('worktree removed {} (receipt {})'.format(display_name(task['worktree']), path))
    else:
        print('worktree kept: ' + display_name(entry['reason']))


def run_prune(root, data, execute=False, pressure=None, min_idle_hours=None, protected=()):
    settings = data.get('prune', {})
    if pressure is None:
        pressure = disk_pressure(root, data)
    rows = prune_worktrees(root)
    main = prune_main(root, data, rows)
    directory = root / settings.get('receipt_dir', '.agents/review/prune')
    protected = tuple(protected) + (Path.cwd(), directory)
    removed, failed = [], False
    with ledger.ledger_lock(root):
        tasks = list(ledger.state(root).values())
        entries = [prune_entry(root, row, rows, main, tasks, settings, pressure, min_idle_hours, protected)
                   for row in rows]
        stuck = stuck_tasks(root, tasks, data, rows, main)
        plan = dict(schema_version=1, execute=execute, pressure=pressure, main=main,
                    worktrees=entries, stuck_tasks=stuck)
        removing = execute and any(e['decision'] == 'would remove' for e in entries)
        path = None if removing else unchanged_prune_receipt(directory, plan)
        unchanged = path is not None
        if not unchanged:
            path, receipt = start_prune_receipt(root, settings, main, execute, pressure)
            receipt.update(plan)
            write_prune_receipt(path, receipt)
        for row, entry in zip(rows, entries):
            if entry['decision'] == 'would remove' and execute:
                # Planning other trees must not make this tree's safety evidence stale before deletion.
                entry.update(prune_entry(root, row, rows, main, tasks, settings, pressure, min_idle_hours, protected))
                if entry['decision'] == 'would remove':
                    if prune_remove(root, row, entry, receipt, path):
                        removed.append(row['worktree'])
                    else:
                        failed = True
                write_prune_receipt(path, receipt)
            print('prune {} {}: {}'.format(entry['decision'], display_name(entry['path']),
                                          display_name(entry['reason'])))
    if stuck:
        print('prune stuck tasks: ' + ', '.join(stuck))
    print('prune removed {}; {}receipt {}'.format(len(removed), 'unchanged; ' if unchanged else '', path))
    return 1 if failed else 0


def cmd_prune(a):
    root = ledger.repo_root()
    try:
        return run_prune(root, config(root), execute=a.execute, min_idle_hours=a.min_idle_hours)
    except OSError as exc:
        fail('prune: ' + str(exc))
