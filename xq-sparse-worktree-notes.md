# xq sparse worktree delivery

Implemented `xq worktree --id <id> --brief <brief.md> [--base <ref>] [--full]` for version 3.10.0.
No repository commits, network requests, task launches or ledger changes were made. Worktrees created by checks are
disposable temporary Git repositories.

## Behavior

- Creates `../<repo>-worktrees/<id>` on `codex/<id>` by default. Config `worktree.dir` and
  `worktree.branch_prefix` override these; `--base` overrides config `main`, otherwise `main` is used.
- Uses `worktree add --no-checkout` at a resolved commit before enabling a cone checkout and checking out files.
  Creation never first materializes a full tree when sparse mode is configured.
- With `worktree.sparse_base` configured, combines existing configured directories with directories from
  backticked paths on `Files:` lines. Selection uses the pinned commit's tree, ignores prose and fenced/commented
  examples, deduplicates directories, and reduces globs to the directory before their first wildcard.
- New file paths use the nearest existing parent. Root files already belong to every cone checkout, so root
  paths and wholly new top-level directories do not force a full checkout. Empty `sparse_base` enables selection
  from the brief alone; omitted/null configuration and `--full` give a full checkout, even from a sparse primary.
- Refuses existing paths and branches. Creation never deletes anything; checkout failures preserve the new
  worktree and branch and print an inspection message.
- Uses the existing process runner and hardened Git worktree commands. Pure path/brief selection stays in core;
  command orchestration stays in CLI. No new dependencies; Python 3.8 syntax and architecture checks pass.

Updated the Codex task-start recipe, compact skill command reference, configuration reference/full example,
package and skill versions, and the 3.10.0 changelog.

## Validation

- Added `tests/test_xq_worktree.py` before implementation. Initial run: 18 failed, 2 passed because the new
  command was absent (the two parser-refusal cases already passed).
- Targeted worktree and architecture checks: 35 passed in 24.45s. Coverage includes sparse base plus brief
  directories, nearest parents, glob prefixes, paths with spaces, base-tree lookup, full overrides and defaults,
  configuration, collision refusals, partial-failure preservation, invalid paths, and the real verify-style
  `worktree_scan` reporting no deleted/modified/index-hidden files for sparse exclusions.
- Default `python3` is Python 3.12 without pytest. Checks use the already installed Python 3.9 pytest instead;
  no dependencies were downloaded. An offline attempt to prepare a temporary Python 3.12 test environment found no
  cached pytest distribution.
- Skill layout, release version, installed-copy and Python 3.8 syntax checks: 8 passed in 3.44s.
- Full suite: `PYTHONDONTWRITEBYTECODE=1 /usr/local/bin/python3.9 -m pytest -q tests` — **1,008 passed,
  1 failed in 1,119.11s (18:39)**. All 27 new worktree cases passed. The one failure is the environment restriction
  below; a completely green full-suite run needs a host that permits process inspection.
- The existing `tests/test_xq.py::test_live_process_counts_find_real_agy_in_long_directory` fails because this
  sandbox denies `ps` (`OSError: cannot read live processes: [Errno 1] Operation not permitted: 'ps'`). An isolated
  rerun reproduced it in 2.24s, and a direct `ps` call was denied too. Prior delivery notes document the same
  environment failure. Process discovery and that test were not changed.
- `git diff --check`: passed.
