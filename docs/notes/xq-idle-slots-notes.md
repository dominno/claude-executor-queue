# xq-idle-slots notes

Root cause: `idle_problems` (read.py) treated an executor as busy when any task ran (`busy = any(...)`), so a free
slot (e.g. 1 of 3 Codex running) was never reported; and `cmd_hook` throttled every idle finding with
`idle_block_every`, even when a queued item was ready.

Changes
- `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/read.py` `idle_problems`: counts running tasks,
  limit = config `limits[ex]`, else `LOCAL_EXECUTOR_LIMITS`, else 1; idle when limit - running > 0 and (queued or
  keep_busy). Message `<ex> idle; N of M slots free; next queued item <id>` (or the no-queue wording) when at least
  one task runs; with zero running the old wording is unchanged (keeps existing assertions). New optional `ready`
  list collects executors with a queued item. Preflight-refusal path untouched.
- `cmd_hook`: throttle applies only when `ready` is empty. Unverified work is still never hidden.
- `references/configuration.md` line 20: keep_busy wording updated (free slot instead of "no running task").
- `tests/test_xq_idle_slots.py`: 7 new tests (2 of 3 free, 3 of 3 none, queued not throttled, keep_busy throttled,
  default limit fallback, no-default executor = 1 slot, unverified first).

Tests: `pytest tests/test_xq_idle_slots.py tests/test_xq_out_of_box.py tests/test_xq_contract.py -q`: 95 passed
(before the change the new file had 5 failed, 2 passed). Full suite not run (lead runs it).

Changed existing assertions: none.

Limits: running count is ledger-only (status running), not live OS processes or closed-but-running slot accounting
that preflight uses; uses `status == running` like the old check.
