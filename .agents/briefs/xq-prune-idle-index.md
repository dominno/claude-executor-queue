# xq-prune-idle-index: xq prune measures idleness from real work, not from git's index refresh
Domain: system
Result: in the skill repo `claude-executor-queue`, `xq.py prune` counts a worktree as idle when only git metadata changed recently (e.g. the index rewritten by `git status`), while a recently changed work file still keeps it, covered by tests.

Context: xq 3.9.0 `prune` (merge 9461580, `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/maintenance.py`) found nothing removable on 2026-11-28 even under disk pressure: every merged worktree reported "creation or modification is below … idle hours" because running `git status` (by the lead, by xq itself, by tests) rewrites the worktree's index, which the idle check counts as a modification. Keep every other safety rule unchanged (ancestor of main, clean, no unique untracked files, lsof, ledger, keep list, keep_if_command, receipts). Work only in this worktree of the skill repo; follow its tests (`python3 -m pytest -q`); do not commit; no network.

1. Base the idle time on the newest of: the worktree creation time and the mtimes of work files (tracked and non-ignored untracked files in the working tree), excluding the worktree's git dir (index, HEAD, logs, refs) and the configured ignored paths.
2. Tests (failing first, temp git repos): a merged, clean worktree whose only recent change is `git status` (index rewritten) is idle; one with a work file modified inside the window is kept; pressure mode with 1 h behaves the same way.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/maintenance.py`, tests under `tests/`, `CHANGELOG.md`, `xq-prune-idle-index-notes.md`
Checks: `python3 -m pytest -q tests/test_xq_prune.py` (the lead runs the full suite)
Notes: `xq-prune-idle-index-notes.md`
