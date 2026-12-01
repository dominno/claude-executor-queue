# xq-idle-queued notes

## Changed
- core/config.py:52 and :80 - `idle_alert_queued` validated like `keep_busy` (list of known executors); error text names it.
- cli/commands/read.py `idle_problems` (docstring + lines ~93-100) - listed executor not in keep_busy: skips the agy keep_busy gate; free slot + queued item gives the normal blocking problem and counts as ready (never throttled); free slot + empty queue prints one stderr line, no block. keep_busy unchanged and wins when in both lists.
- references/configuration.md - new table row.
- tests/test_xq_idle_queued.py - 10 cases (8 tests, one parametrized x3).

## Tests
Targeted run: 105 passed (idle_queued 10, idle_slots, out_of_box, contract). New file failed 7/10 before the change.

## Limits
Full suite not run. Warning prints on every hook call (no throttle). Nothing committed.
