# xq-force-reason: a forced verify or merge always records why
Result: `xq verify --force` and `xq merge --force` refuse to run without `--reason "<text>"`, the reason is stored in the ledger event and shown by `status --id`/`events`, and the Stop hook warns about forced events that have no reason (legacy entries), proven by the test suite.

Context: an architecture audit in a project using xq (ai_video_studio, 2026-12-06, finding NEW-forced-merges-unverified) counted 59 merges recorded with `force=true` since 2026-11-21, 7 of them on a verdict other than pass or without a verdict, and none with a recorded reason. The most common legitimate cause: a delivery rebased onto main gets a new head that is "not a descendant of base", so the lead re-records the verdict with `--force`; the reason lived only in free-text evidence. Add a required `--reason` (1–300 chars, single line) whenever `--force` is given to `verify` or `merge`; store it as `force_reason` on the event; print it in `status --id` and `events`; the Stop hook (`hook`) reports forced events without `force_reason` as a warning (never a block). Keep every other behaviour and the ledger format backward compatible (old events without the field stay valid).

## Acceptance
Files: the xq CLI and core modules this needs under `.claude/skills/executor-queue/scripts/`, their tests under `tests/`, `CHANGELOG.md`, `README.md` (the force section), `xq-force-reason-notes.md` at the repo root
Checks: `python3 -m pytest -q tests`
Notes: `xq-force-reason-notes.md`
