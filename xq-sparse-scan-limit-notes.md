# Sparse worktree scan limit

Implemented the scan-budget fix and documented it under 3.10.1 in `CHANGELOG.md`. No commits, network
requests, task launches or ledger changes were made. Test repositories are disposable temporary directories.

## Changes

- `worktree_scan` requests the complete scratch-index status listing, classifies absent tracked paths with
  an uppercase `S` index flag as sparse exclusions, then applies `WORKTREE_SCAN_LIMIT` to real changes.
  The separate `sparse` list includes all exclusions; modified, hidden and untracked paths share the budget.
- Staged additions still become modified paths. An untracked file outside the sparse cone is still listed,
  and an ordinary in-cone deletion remains modified. Assume-unchanged paths, including deleted ones, remain
  index-hidden. An index-flag listing failure still warns and treats paths conservatively as changes.
- The index-flag query temporarily overrides `core.sparseCheckout=false` for that read only. Otherwise Git
  clears skip-worktree flags in memory for materialized sparse files even in `ls-files -v` output, losing
  their index-hidden label. The real index and repository configuration are not changed.
- Reuses Git's existing NUL-separated status and index listings instead of interpreting cone patterns.
  Missing ancestor directories are checked once per scan, avoiding individual file stats for entirely
  absent sparse directories and any recursive filesystem walk. Existing directories still get individual
  file checks, so materialized files are not mistaken for exclusions. Sparse membership uses a set rather
  than repeated linear searches through thousands of excluded paths.
- Uses only the standard library and Python 3.8-compatible syntax. Other `worktree_status` callers keep
  their existing bounded behavior; only `worktree_scan` requests unlimited input for classification.

## Validation

- Tests were added before implementation. With a small test limit applied to both the constant and the
  original helper's captured default, the sparse regression and hidden-path safety case failed; the full
  checkout truncation case passed.
- The sparse regression excludes more files than its four-entry limit, then checks a modification, an
  in-cone deletion, a staged addition and an untracked file outside the cone. All four are reported, all
  exclusions are separate, and no status-truncation note is printed.
- The full checkout regression checks the two-entry cap and its truncation note. The sparse safety case
  checks a materialized skip-worktree edit plus modified and deleted assume-unchanged paths.
- `tests/test_xq_worktree.py`: **30 passed in 18.97s**.
- A separate temporary cone worktree with **27,600 excluded tracked files** reported a modification,
  deletion, staged addition and outside-cone untracked file without truncation. Its scan took **0.73s**
  and made **zero individual excluded-file `lstat` calls** under the wholly absent excluded directory.
- Default `python3` is Python 3.12 without pytest. Validation uses the already installed pure-Python pytest
  from `/usr/local/lib/python3.9/site-packages` through `PYTHONPATH`, with third-party plugin autoload
  disabled and bytecode writes disabled. No packages were downloaded or installed.
- Full suite command:
  `PYTHONPATH=/usr/local/lib/python3.9/site-packages PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests`.
  Result: **1,011 passed, 1 failed in 1,048.60s (17:28)**. All 30 worktree tests passed, along with the
  architecture, Python 3.8 syntax and existing index-hidden/sparse-checkout safety checks.
- The sole failure is the unchanged
  `tests/test_xq.py::test_live_process_counts_find_real_agy_in_long_directory`: this sandbox denies `ps`,
  producing `OSError: cannot read live processes: [Errno 1] Operation not permitted: 'ps'`. A separate direct
  `ps` call also returned `operation not permitted`. The previous sparse-worktree delivery notes record
  the same environment failure. No test was skipped or weakened; a fully green full-suite run requires
  an environment that permits this process query. Full output: `/private/tmp/xq-sparse-scan-limit-pytest.log`.
- `git diff --check`: passed.
