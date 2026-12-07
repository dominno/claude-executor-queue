# xq-prune-idle-ignored

## Changes

- `prune_activity` includes ignored paths using a second NUL-separated
  `git ls-files --others --ignored --exclude-standard -z` query, alongside the
  existing tracked and non-ignored untracked query.
- File mtimes include ignored renders that Git would delete during ordinary
  worktree removal. Directory mtimes remain excluded; symlinks use `lstat`
  rather than their targets' timestamps.
- Missing listed paths are skipped on `FileNotFoundError`, allowing deleted
  tracked files to reach the normal cleanliness refusal. Other filesystem
  errors retain the conservative safety-check refusal.
- Worktree creation guards, Git metadata exclusion, index-refresh regressions,
  normal/pressure thresholds and other cleanup rules remain in place.
- Corrected the Unreleased changelog entry from attempt 1. Its implementation
  notes remain unchanged as historical evidence.

## Regression coverage

- An old, merged, clean worktree with a recent ignored file stays intact at both
  normal and disk-pressure thresholds. Covers `.gitignore`, `.git/info/exclude`,
  and filenames containing spaces and a newline; asserts the file survives and
  the receipt records the idle guard.
- A deleted tracked file produces a successful prune command with a normal
  not-clean keep decision, rather than an unavailable safety check, at both
  thresholds.
- Recent directory mtimes alone do not reset idle time. An ignored symlink's
  own mtime controls activity without traversing its external directory target.
- Existing recent-index/other-Git-metadata tests and old ignored-output removal
  coverage remain.

## Validation

- Requested `python3 -m pytest -q tests/test_xq_prune.py` could not start:
  `/usr/local/bin/python3` has no pytest. No dependencies installed or network used.
- Failing-first run, before the implementation change:
  `/usr/local/bin/python3.9 -m pytest -q tests/test_xq_prune.py`:
  **11 failed, 68 passed in 53.42s**. Failures were the eight recent ignored-file
  cases, two deleted-tracked-file cases and recent ignored-symlink case.
- Final `/usr/local/bin/python3.9 -m pytest -q tests/test_xq_prune.py`:
  **79 passed in 51.02s**.
- `/usr/local/bin/python3.9 -m pytest -q tests/test_architecture.py`:
  **8 passed in 0.61s**.
- `git diff --check`: passed. Final scope review shows exactly the four requested
  delivery files (three modified tracked files and this new notes file).

All changes are confined to this worktree and the four requested delivery files.
No commit, push, merge or network operation was performed.
