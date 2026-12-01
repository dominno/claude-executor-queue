# xq merge closes its worktree

## Changes

- `cmd_merge` appends the existing merge event before attempting cleanup. The successful merge exit
  code remains zero when cleanup refuses or raises, including receipt failures.
- Cleanup selects only the task's registered worktree and calls the existing `prune_decision` and
  `prune_remove`. Receipt creation and decision-to-receipt conversion are shared with normal prune.
  Branches are retained; removal uses the existing Git argv without a shell or additional force.
- Merge cleanup passes zero idle hours. Zero skips the activity wait, including future file timestamps,
  while retaining ancestry, both cleanliness checks, protected paths, keep lists, project commands,
  registered nested worktrees and process-cwd checks. Another unmerged task on the same worktree keeps it.
- `prune.on_merge` defaults to true. Boolean false returns before cleanup probes or receipt creation
  and prints no cleanup output. Configuration rejects strings, integers and null for this switch.
- Cleanup reports `worktree removed <path> (receipt <file>)` or `worktree kept: <reason>`.
  If the final receipt update fails after successful removal, it reports removal plus a receipt warning;
  the pre-removal receipt remains available. A receipt failure before removal preserves the tree.
- Extracted the existing non-pass peer warning into `warn_merge_peers` to keep `cmd_merge` within
  the architecture test's function-length limit. `SKILL.md` remains at 125 lines.
- Updated `SKILL.md` and the Unreleased changelog entry.

## Verification

- Added tests first in `tests/test_xq_prune.py`. The initial focused run reported **22 failed, 17 passed**:
  new cleanup/output/config-validation cases failed before implementation, and existing cases plus the
  opt-out scenario passed.
- All Git repositories and worktrees exercised by these tests are temporary. Process cwd and resource
  probes are deterministic stubs; no real worktree was pruned.
- Default `/usr/local/bin/python3` has no pytest. Used the existing local environment by prefixing
  `PATH=/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin:$PATH`; installed no packages.
- `python3 -m pytest tests/test_xq_prune.py tests/test_architecture.py -q` with that PATH:
  **110 passed in 94.90s**.
- `python3 -m pytest tests -q` with that PATH: **1 failed, 1084 passed in 1496.07s (24:56)**.
- The full run reported `test_live_process_counts_find_real_agy_in_long_directory` failing because
  this sandbox denies `ps` with `Operation not permitted`. An isolated rerun reproduced it, and
  running the same test from an untouched `git archive HEAD` snapshot reproduced the identical error
  (**1 failed**). The process runner and this existing test were not modified.
- `git diff --check`: passed after the full suite and final notes update.

No network operations, commits, skill installation, or pruning of real worktrees were performed.
The lead retains the full-suite rerun and installed-skill update described in the brief.
