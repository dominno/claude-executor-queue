# xq close the end

## Changes

- `verify --id <old> --verdict superseded --by <replacement-id>` requires a finished task with a
  `fixes`/`reject` verdict and a ledger-merged replacement. It validates the target, rejects self-replacement,
  retains executor close guards, and appends exactly one existing `close` event with
  `reason: superseded-by:<replacement-id>`. The old review verdict and evidence remain intact.
- `--by` names the replacement for this verdict; evidence is optional only for superseded. Other verdicts
  still require a nonempty reader and evidence. Delivery/sensitive/scope flags do not apply to superseded.
  The existing `close --reason superseded-by:<id>` records the same close event; its earlier fix-loop
  behavior (a known replacement before merge) remains compatible.
- Closed terminal tasks no longer fail prune's unverified-task guard or merge cleanup's other-open-task
  guard. Running/queued entries still protect their worktree even when closed. All ancestry, cleanliness,
  cwd, keep-list and process checks remain in force.
- Prune and the Stop hook list stuck IDs: open, unmerged, non-imported tasks with registered worktree
  HEADs reachable from main and HEAD commit times strictly older than 48 hours. This uses the current
  registered HEAD, not the task's recorded delivery or assignment timestamp. Missing Git information
  makes no stuck claim and never grants removal permission.
- Stuck detection batches the worktree inventory and main history. Hook Git calls do not grow with task
  count; status acquires no new Git queries. Prune reuses its existing inventory/main snapshot.
- Prune computes the full decision plan under the ledger lock and compares it with the most recently
  modified receipt. Identical decisions, stuck IDs, main, execute mode and pressure reuse that receipt
  with an `unchanged` message; its bytes and mtime are untouched. Changed plans create a fresh receipt.
  Missing, incomplete or unreadable receipts cannot establish an unchanged plan.
- Execute removal attempts always obtain a fresh receipt, including retry after interruption. The full
  plan and each removal-pending transition are fsynced before deletion. Safety checks run again immediately
  before each removal because planning the other worktrees may take time. Merge cleanup retains its
  existing receipt behavior.
- Updated `SKILL.md` and `CHANGELOG.md`. CLI/parser changes are limited to dispatching the new verdict
  and making evidence conditionally required; the nearby finish code used by xq-failed-reason is untouched.

## Verification

Used the lead-provided interpreter, without installing packages:
`/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3`.

- Wrote `tests/test_xq_close_the_end.py` first. Initial run: **14 failed, 6 passed**.
- Required focused/architecture command:
  `/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3 -m pytest tests/test_xq_close_the_end.py tests/test_architecture.py -q`
  — **32 passed** (24 regression cases and 8 architecture checks).
- Existing prune coverage:
  `/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3 -m pytest tests/test_xq_prune.py -q`
  — **102 passed**.
- Existing close/hook compatibility coverage:
  `/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3 -m pytest tests/test_xq.py -q -k 'superseded or close_and_open_integration or every_subcommand_and_option_has_help or hook'`
  — **25 passed, 647 deselected**.
- The two broader runs emitted pytest cleanup warnings (`Errno 22` while deleting old pytest garbage
  directories); no test failed. The focused run completed without warnings.
- `git diff --check`: passed.

All test repositories/worktrees are temporary and offline; no real queue worktree was pruned. No network
operations or repository commits were performed. The lead retains the full-suite run.
