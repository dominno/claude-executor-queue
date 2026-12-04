# xq-codex-cloud-reapply: codex-cloud apply can run again after a recollect or a refused apply
Domain: system
Result: `codex-cloud-apply` uses a branch name unique to the applied diff (e.g. `<prefix><id>-<sha12>`) recorded in its `seen` row, so a second apply after `--recollect` or after a refused apply works without deleting branches by hand, a refused apply removes its fresh worktree and branch (or records them for prune), and the review nits below are closed, proven by tests.

Context: second independent review of the codex-cloud executor (merged in 3.12.0; see `codex-cloud-notes.md`). Important finding: `apply_target` always uses `worktree.branch_prefix + id` (`codex_cloud_diff.py:287`, `:297-299`), so apply into wt1, `--recollect`, apply into wt2 fails with "branch … already exists; pass a new --worktree path or delete that branch" — a new path never helps. Nits: (1) a failed `git apply` or staged-check refusal leaves an unrecorded worktree and branch (`:331-337`), possibly holding the refused symlink — remove them (`git worktree remove --force` + `branch -D`) or record a `seen` row prune can act on; (2) `--worktree <main>/nested` is accepted — refuse any path under the primary checkout (resolve the parent first); (3) the per-file size cap counts per diff section, so two 600 KB sections for one new file pass a 1 MiB cap — sum per path in `inspect_cloud_diff`; (4) collect reads `codex cloud diff` in text mode, turning CRLF/CR into LF — capture bytes (as `run_input` does) so the saved diff is byte-exact. Keep every existing guarantee (git as parser of record, hashed bytes on stdin, fresh worktree only, pass needs applied sha == collected sha). Work in this worktree only; do not commit; no network. Run tests with `/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3 -m pytest …` (the system python3 has no pytest).

1. Tests first for the re-apply path and each nit.
2. Implement.
3. Run the focused tests and the architecture test; the lead runs the full suite.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/adapters/codex_cloud_diff.py`, `.claude/skills/executor-queue/scripts/executor_queue/adapters/codex_cloud.py` only if needed, `.claude/skills/executor-queue/scripts/executor_queue/port/runner.py` only if needed, `tests/test_xq_codex_cloud.py`, `CHANGELOG.md`, `xq-codex-cloud-reapply-notes.md`
Checks: `python3 -m pytest tests/test_xq_codex_cloud.py tests/test_architecture.py -q`
Notes: `xq-codex-cloud-reapply-notes.md`
