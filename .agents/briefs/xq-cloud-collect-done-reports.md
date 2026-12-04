# xq-cloud-collect-done-reports: cloud-collect imports a session's done/blocked status reports instead of leaving the batch "running"
Domain: system
Result: `xq.py cloud-collect --branch <session>` finishes every task of a batch whose `.agents/cloud-status/<id>.json` reports say `done` or `blocked`, or prints for each one the exact reason it refused, reproduced first by a failing test with a batch shaped like the 2026-11-28 consumer incident.

Context: in the consumer repo `ai_video_studio`, cloud batch 26 (20 tasks c447..c466, envelope recorded by `cloud-envelope`, pinned base, one session branch `claude/cloud-batch-26`) pushed one status JSON per task (18 `"status": "done"`, 2 `"blocked"`; fields `task`, `status`, `summary`, `tests` [list of {cmd,result}], plus the session's own notes). `xq.py cloud-collect --branch claude/cloud-batch-26` printed only `cloud progress: running 20` and the generic `Next:` line; the tasks stayed `running` until the lead used `finish --force`. Batch 27 (6 tasks, all done) collected fine. A suspected cause, unconfirmed: `select_cloud_batches` in `adapters/cloud_collect.py` drops a whole batch when any task has a PROBLEM (e.g. blocked tasks without a head, distinct-head check, or a report failing `validate_report`), and the reason may not be printed. Work only in this worktree; follow the repo's tests (`python3 -m pytest -q`); no network; do not commit.

1. Reproduce in a temp git repo fixture: a 20-task batch with 18 done and 2 blocked reports on one session branch (include a blocked report shaped like a session that reverted its change, so its head equals the base). Write the failing test first.
2. Find the real cause and fix it so done tasks are finished and blocked tasks are recorded blocked; where a refusal is correct, print `PROBLEM <id>: <reason>` for that task (never a silent "running").
3. Keep every existing safety rule (pinned base, sensitive-path review, single session branch, distinct done heads, report size/hash).

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/adapters/cloud_collect.py` (and whichever adapter the cause is in), tests under `tests/`, `CHANGELOG.md`, `xq-cloud-collect-done-reports-notes.md`
Checks: `python3 -m pytest -q tests -k cloud`
Notes: `xq-cloud-collect-done-reports-notes.md`
