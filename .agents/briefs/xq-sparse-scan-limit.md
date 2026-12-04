# xq-sparse-scan-limit: a sparse worktree's scan is never truncated by its sparse-checkout exclusions
Domain: system
Result: `worktree_scan` in `.claude/skills/executor-queue/scripts/executor_queue/adapters/codex_worktree.py` counts sparse-checkout exclusions (tracked, skip-worktree, absent from disk) separately from the `WORKTREE_SCAN_LIMIT` budget, so a cone sparse worktree made by `xq worktree` with tens of thousands of excluded files still reports every real modified, deleted, staged and untracked path, covered by tests.

Context: xq 3.10.0 added `xq worktree` (cone sparse checkout). In a consumer repository a sparse task worktree excludes ~27 600 of ~33 600 tracked files; `worktree_scan` compares the worktree with a scratch index of the full HEAD (`scratch_index`, `worktree_status`), every excluded file appears in `deleted`, the 5 000-entry listing limit (`WORKTREE_SCAN_LIMIT`, line 80) is hit and `verify` prints "NOTE …: status listing stopped after 5000 entries" — real changes after the cut-off could be missed. The sparse classification already exists (`sparse_absent`, the `sparse` list in `worktree_scan`). Keep every safety property: a skip-worktree path that IS present on disk, or an assume-unchanged path, is still reported as index-hidden; an untracked file outside the sparse cone is still reported; a real deletion of a file inside the cone is still a deletion. Prefer asking git for the sparse patterns (`git sparse-checkout list`, `core.sparseCheckoutCone`) or passing pathspecs over walking the excluded files. Stdlib only, Python 3.8+. Update `CHANGELOG.md` (3.10.1). Do not commit.

1. Tests first in `tests/test_xq_worktree.py` (temp repos): a cone sparse worktree with more excluded files than a small test limit (monkeypatch the limit) reports one real modification, one untracked file outside the cone and one deleted in-cone file, with no truncation note; a full worktree over the limit still prints the note.
2. Implement.
3. `python3 -m pytest -q tests` passes.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/adapters/codex_worktree.py`, `tests/test_xq_worktree.py`, `CHANGELOG.md`, `xq-sparse-scan-limit-notes.md`
Checks: `python3 -m pytest -q tests` (the lead runs it)
Notes: `xq-sparse-scan-limit-notes.md`
