# xq-idle-slots: the Stop hook flags a free executor slot, and a ready queued brief is never throttled
Result: `xq.py hook` reports an executor as idle when it has a free slot (limit minus running > 0) and queued work or keep_busy, and the `idle_block_every` throttle applies only when no queued item is ready, covered by tests.

Context: field report from ai_video_studio 2026-12-01 (Fable advisor analysis): `idle_problems` in `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/read.py:81-101` treats an executor as busy when ANY task runs (`busy = any(...)`, line 88), so Codex with 1 of 3 slots used is never "idle"; and `idle_throttled` (lines 145-148, 161+) downgrades an idle finding to a stderr note for `idle_block_every` even when a queued brief is ready, although launching it is one command. Change:
1. Slots: running count per executor versus its limit. Limits come from the project config `limits` (e.g. `{"codex": 3, "agy": 1}`), falling back to the adapter's or `LOCAL_EXECUTOR_LIMITS` default, and to 1 when none is configured. Report `<executor> idle; N of M slots free; next queued item <id>` (or the existing no-queue wording). Keep the existing preflight-capacity refusal path for local executors unchanged: a refused preflight still suppresses the idle problem with its stderr note.
2. Throttle: when an executor has a queued item and a free slot, never throttle (block every time). Keep the `idle_block_every` throttle only for "idle, queue empty" (keep_busy without queued work). Unverified work is never hidden (existing test `test_hook_idle_throttle_never_hides_unverified_work`).
Keep all existing tests passing; change an existing assertion only where the new slot wording is the point, and say which in the notes. Update the hook section of `.claude/skills/executor-queue/SKILL.md` or README only if they state the old "any running task = busy" rule. No network; do not commit.

Tests first in a new file `tests/test_xq_idle_slots.py`, using the fixtures in `tests/conftest.py` and the patterns in `tests/test_xq_out_of_box.py:191-230` and `tests/test_xq_contract.py:221`: 1 of 3 Codex slots running with a queued item gives an idle problem naming "2 of 3 slots free". 3 of 3 running gives none. A queued item is not throttled within the interval. keep_busy with no queued item is throttled as before. A limit missing from config falls back. Unverified work is still reported first.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/read.py`, `tests/test_xq_idle_slots.py`, existing test files only if a wording assertion must change, `xq-idle-slots-notes.md` (repo root, like the other notes)
Checks: `python3 -m pytest tests -q` (the lead runs it)
Notes: `xq-idle-slots-notes.md`
