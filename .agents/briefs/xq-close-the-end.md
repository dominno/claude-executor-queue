# xq-close-the-end: superseded tasks close, stuck tasks are listed, prune writes only on change
Domain: system
Result: `xq verify --verdict superseded --by <id>` closes a `fixes`/`reject` task replaced by a merged one, `xq prune` (and the Stop hook summary) lists "stuck" tasks — worktree head is an ancestor of main and older than 48 h — and prune writes its receipt only when its decisions changed since the last receipt.
Retires: the hand use of `close --reason superseded-by:<id>` for this case (kept as an alias that records the same event)

Context: ai_video_studio hygiene plan row 1 (`courses/phase4/evidence/architecture-hygiene-plan-2026-12-01.md` in that repo; backlog T-2026-12-01-03). Already in xq: `merge` removes the worktree (`prune.on_merge`, `tests/test_xq_prune.py:445`); `close --reason superseded-by:` in `cli/commands/record.py` (~line 222). The observed failures: merged worktrees kept because a replaced task stayed `fixes`; prune ran every 6 h, removed 0 and wrote a receipt each time (hundreds of identical receipts). Read `SKILL.md`, `tests/conftest.py`, `tests/test_architecture.py`; one ledger event per decision; no git calls per task in hot paths (keep `status`/`hook` fast). Document each change in `SKILL.md` and `CHANGELOG.md`. No network; do not commit.

1. Tests first in `tests/test_xq_close_the_end.py`: superseded verdict closes the task and frees its worktree for prune; a stuck task is listed by prune and the hook; two prunes with no change write one receipt.
2. Implement; run the focused tests and the architecture test.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/record.py`, the prune and hook modules that change, `.claude/skills/executor-queue/SKILL.md`, `CHANGELOG.md`, `tests/test_xq_close_the_end.py`, `xq-close-the-end-notes.md`
Checks: `python3 -m pytest tests/test_xq_close_the_end.py tests/test_architecture.py -q` (the lead runs the full suite)
Notes: `xq-close-the-end-notes.md`
