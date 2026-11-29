# Read-only executor runs

Implemented the read-only run lifecycle for 3.11.0. No commits were made. Tests use disposable temporary
repositories; no executors or network operations were launched.

## Changes

- `assign --read-only` records `read_only: true` on the attempt and permits a run without a worktree or
  commit. `--worktree` is refused even with `--force`. Optional external `--job` IDs cannot reuse an ID
  recorded by a write task for that executor, including older assignments in the event history.
- `finish` records read-only output completion without collecting worktree delivery fields.
- `verify` records the verdict, checker and evidence before any delivery, head, adapter, sensitive-path or
  declared-scope check. No delivery head or verified head is recorded. Delivery-related verification flags
  are unused for read-only runs. Checker/evidence must be nonempty; executor names cannot identify the
  checker, even with `--force`. Existing task-state and forced-reconciliation rules are preserved.
- With `XQ_ROOT` pointing at the owning ledger repository, read-only verification invokes no Git commands,
  including when called from a non-Git scratch directory. Its ledger lock skips refreshing Git exclusions
  already installed at assignment. A task that changes to a write attempt while waiting on the lock gets
  the ordinary exclusion checks restored. Without `XQ_ROOT`, existing Git root discovery still applies.
- `merge` refuses read-only runs even with `--force`. A passed run leaves `status --open`, and JSON status
  reports `read_only: true`. The Stop hook clears its unverified warning after verification and no longer
  suggests a Git head when a read-only run needs a verdict.
- Running read-only tasks retain ordinary executor slot accounting; preflight with a Codex limit of one
  refuses another launch while one is running and admits it after finish.
- Normal write-task checks and non-read-only event/status shapes remain unchanged. The flag is recorded per
  attempt; assigning a later write attempt does not inherit it. Only standard-library runtime code and
  Python 3.8-compatible syntax were added.
- Added the “Read-only runs” recipe in `references/codex.md`, the compact workflow in `SKILL.md`, and the
  3.11.0 changelog/version update. The skill remains at its 125-line limit.

## Validation

- Tests were written before implementation. The first runnable focused suite gave **30 failed, 1 passed**:
  the new cases failed on the missing `--read-only` option, while the normal Codex regression passed.
- `tests/test_xq_read_only.py`: **31 passed** after implementation (33 after the empty-worktree edge cases).
- Focused read-only and architecture suite: **39 passed**. Assertions fail on any Git process query during
  read-only verification (including nested ledger appends), cover pass/fixes/reject and unused delivery
  flags, and exercise independent evidence, forced merge refusal, hook quietness, preflight limits, invalid
  assignment combinations, external run IDs, per-attempt state and ordinary worktree/commit requirements.
- The default Python 3.12 has no pytest module. Initial runs used the already installed pytest in
  `/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin`, placed first on `PATH`; no package was
  installed. That pytest also emitted cleanup warnings while trying to remove old temporary directories
  outside this task's writable scope.
- Final focused read-only, architecture, skill-layout and existing CLI-help checks: **50 passed in 19.50s**, using the default
  Python with the already installed pytest exposed through `PYTHONPATH=/usr/local/lib/python3.9/site-packages`,
  plugin autoload and bytecode writes disabled, and an isolated `/private/tmp` basetemp.
- A standalone subprocess smoke check assigned and finished a read-only run from a scratch directory with
  an unborn owning repository (zero commits). After moving its `.git` metadata out of the way, deterministic
  JSON validation, `verify` and `status --open` still succeeded using `XQ_ROOT`.
- The full run caught an exact-help-text compatibility assertion in the existing CLI tests. Restored the
  original `--head` help and put the read-only exception in the verify command description; the existing
  assertion passes in the final 50-test focused run above.
- An isolated rerun of `test_live_process_counts_find_real_agy_in_long_directory` fails with
  `OSError: cannot read live processes: [Errno 1] Operation not permitted: 'ps'`. A direct `ps` probe is also
  denied by this sandbox. This existing environment limitation was already recorded in earlier repository
  delivery notes. The test remains enabled and unchanged. Isolated output:
  `/private/tmp/xq-read-only-process-probe.log`.
- Lead-run full suite command:
  `PATH=/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin:$PATH python3 -m pytest -q tests`.
  Result: **1,041 passed, 2 failed in 1,065.00s (17:45)**. Its CLI-help failure was fixed during that run
  and explicitly rerun successfully as part of the final 50-test check. The other failure is the unchanged
  sandbox-denied `ps` test described above. Failure details and final summary:
  `/private/tmp/xq-read-only-full-suite-result.log`.
- The full run collected the original 31 new read-only cases. The two additional empty-worktree cases were
  added during that run and passed in the final focused check (33 read-only cases total). All read-only
  cases executed in the full run passed. Final focused log: `/private/tmp/xq-read-only-final-checks.log`.
- No tests were skipped or weakened. A fully green full-suite result still requires an environment that
  permits the existing live-process test to invoke `ps`.
- `git diff --check`: passed.

## Usage boundary

The flag records the caller's read-only contract; xq does not enforce an executor sandbox or run the schema
validator. Run the checker yourself and record its actual evidence. External console/backend job IDs are
metadata; finish those runs explicitly rather than polling them as worktree companion registrations.
