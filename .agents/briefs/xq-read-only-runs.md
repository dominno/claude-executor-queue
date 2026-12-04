# xq-read-only-runs: a read-only executor run is recorded and verified without a worktree or a commit
Domain: system
Result: xq records a read-only executor run (`assign --read-only`, no worktree, no commit) and accepts its verification by a deterministic checker without any head or worktree check, so the Stop hook treats a verified read-only run as finished, with tests and documentation.

Context: a consumer (ai_video_studio, goal G09) runs Codex from a local console as a backend job: read-only (no `--write`), in a fresh scratch input folder, never in a git worktree; its JSON output is checked by a deterministic schema validator, not a person. Today `cmd_verify` (`.claude/skills/executor-queue/scripts/executor_queue/cli/commands/record.py:83-110`) calls the executor adapter's `verify_delivery` / `check_verified_head` with `checkout = t.get('worktree') or str(root)`, which assumes a worktree delivery; and the Stop hook (`xq.py hook`) blocks while a finished task has no verification. Add a `read_only` flag on the task (set at assign, refused together with `--worktree` or `--job` pointing at a write task), skip every delivery/head/sensitive-path/scope check for such a task in `verify` (a pass still needs nonempty `--by` that is not an executor name and nonempty evidence), and refuse `merge` for it (nothing to merge). Keep every existing behaviour for normal tasks. `preflight --executor codex` still counts a running read-only task toward the codex limit. Document the flow in `references/codex.md` ("Read-only runs") and `SKILL.md`; add `CHANGELOG.md` 3.11.0. Stdlib only, Python 3.8+. Do not commit.

1. Tests first (temp repos): assign read-only → finish → verify pass without head; verify of a read-only task never touches git; merge refused; hook quiet after the verify; a normal codex task still needs its worktree checks; preflight counts the read-only run.
2. Implement.
3. `python3 -m pytest -q tests` passes.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/record.py`, `cli/parser.py`, the core module that holds task state, the hook module if needed, `tests/test_xq_read_only.py`, `.claude/skills/executor-queue/references/codex.md`, `SKILL.md`, `CHANGELOG.md`, `xq-read-only-runs-notes.md`
Checks: `python3 -m pytest -q tests` (the lead runs it)
Notes: `xq-read-only-runs-notes.md`
