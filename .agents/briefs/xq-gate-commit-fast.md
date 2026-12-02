# xq-gate-commit-fast: gate-commit answers in under a second on a large repository
Domain: system
Result: `xq gate-commit` during a merge in the ai_video_studio checkout (a large repository) finishes in under one second while giving the same decisions, because it no longer enumerates every object with `git cat-file --batch-all-objects`.
Retires: none — new capability (performance fix inside gate.py)

Context: follow-up to xq-merge-commit-gate (merged in the executor-queue repo, commit after c4e2ac1; `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/gate.py`). The lead's probe on 2026-12-02 in /Users/dominik/aurora_projects/ai_video_studio (a repository with a very large object store) refused an unverified merge correctly, but merge + commit took ~33 s, most of it in `gate_history`: it lists every object (`cat-file --batch-all-objects --unordered`) to filter ledger heads that still exist. Replace that with a single `git cat-file --batch-check` fed only the candidate SHAs on stdin (missing objects print "missing" and are skipped) or an equivalent bounded query; keep `git log --ignore-missing` for the edges. Behaviour must not change: the existing `tests/test_xq_gate_commit.py` cases all pass unchanged. Add a test that fails if `--batch-all-objects` (or any per-task git call) is used again, e.g. by recording the runner's argv in the fake runner. Document the timing in the notes. No network; do not commit.

1. Test first (runner argv recorded; no `--batch-all-objects`).
2. Replace the enumeration and run the gate and architecture tests.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/gate.py`, `tests/test_xq_gate_commit.py`, `xq-gate-commit-fast-notes.md`
Checks: `python3 -m pytest tests/test_xq_gate_commit.py tests/test_architecture.py -q` (the lead times a real merge in ai_video_studio)
Notes: `xq-gate-commit-fast-notes.md`
