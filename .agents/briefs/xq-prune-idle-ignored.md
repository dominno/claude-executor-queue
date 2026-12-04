# xq-prune-idle-ignored: xq prune still counts fresh ignored files as activity and never crashes on a deleted tracked file
Domain: system
Result: `prune_activity` counts the mtimes of tracked, untracked and ignored work files (everything under the checkout except its git metadata), skips paths missing from disk, and a fresh ignored file keeps a worktree, covered by tests.

Context: attempt 1 (commit e24ca5f on this branch, `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/maintenance.py`) correctly stopped counting the git index and other git-dir files, but its brief wrongly asked to drop ignored files: `git worktree remove` without `--force` deletes ignored files, so a worktree whose only recent work is an ignored render (for example `artifacts/` in a consumer repo) would now be prunable immediately and lose that file. It also calls `lstat` on every `ls-files --cached` path, which raises for a tracked file deleted from disk because the idle guard runs before `prune_clean`. Keep everything else from attempt 1. Work only in this worktree; do not commit; no network.

1. Count ignored files too (e.g. add `git ls-files --others --ignored --exclude-standard -z`, or walk the checkout excluding only the worktree's git dir and the `.git` file); never follow symlinks; keep directory mtimes out.
2. Skip a listed path that no longer exists instead of raising.
3. Tests (failing first): an old merged clean worktree with a freshly written ignored file is kept; one whose only recent change is the index is idle (existing test stays); a deleted tracked file does not crash `prune` (the worktree is then refused as not clean).

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/maintenance.py`, `tests/test_xq_prune.py`, `CHANGELOG.md`, `xq-prune-idle-ignored-notes.md`
Checks: `python3 -m pytest -q tests/test_xq_prune.py`
Notes: `xq-prune-idle-ignored-notes.md`
