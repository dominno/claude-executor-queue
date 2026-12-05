# xq-merge-salvage-hook: a merged worktree with only salvageable leftovers is salvaged and removed by the merge
Domain: system
Result: `xq merge` runs an optional project `prune.salvage_command` when the keep check keeps a merged worktree for leftovers, then re-checks and removes it, and `xq hook` warns about merged tasks whose worktree is still on disk, proven by tests.

Context: Thinking-in-Systems rollout step 2 (intervention 5 "atomic close", `courses/phase4/briefs/systems-thinking-rollout.md` in the ai_video_studio repo). On 2026-12-05 every `xq merge` printed "worktree kept: keep_if_command returned non-zero" and seven merged worktrees (about 11 GB) stayed until the lead salvaged and removed them by hand. Work in the claude-executor-queue repository (generic skill; projects plug in their own commands). Earlier slice for the pattern: `.agents/briefs/xq-merge-closes-worktree.md` and its notes.

1. Tests first (`tests/test_xq_prune.py` or a new file): keep-check refuses → salvage command runs with the worktree path appended (root cwd, argv, no shell, timeout) → keep-check passes → worktree removed with a receipt naming the salvage; salvage exit non-zero or timeout → worktree kept with that reason, merge still recorded; no salvage command configured → today's behaviour unchanged; a worktree that another open task uses is never salvaged; `xq hook` prints one warning line per merged task whose worktree still exists (not a block).
2. Implement the config key `prune.salvage_command` (same shape as `keep_if_command`), the call in the merge cleanup path only (never in idle prune), the hook warning and the `SKILL.md` line.

## Acceptance
Files: `skill/executor-queue/scripts/executor_queue/**` files this needs, `skill/executor-queue/SKILL.md`, tests under `tests/`, `xq-merge-salvage-hook-notes.md`
Checks: `python3 -m pytest tests/test_xq_prune.py tests/test_architecture.py -q` then `python3 -m pytest tests -q`
Notes: `xq-merge-salvage-hook-notes.md`
