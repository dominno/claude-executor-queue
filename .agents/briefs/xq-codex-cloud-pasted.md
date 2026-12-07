# xq-codex-cloud-pasted: track a Codex Cloud batch the user pasted by hand

Context (2026-12-07, ai_video_studio):
- The user pastes Codex Cloud prompts by hand. Automatic `codex exec --cloud` submission is not used.
- `xq assign --executor codex-cloud` without `--submit` records the task as `queued`, and nothing can move it on.
- The hook then reports "codex-cloud idle; next queued item …" while Codex Cloud is working.
- Once the branch is pushed, `cloud-collect` and `verify` refuse a task that "never launched".

The batch protocol: one batch prompt per branch `codex/cloud-batch-NN`. The run first pushes a claim commit. Its message is `batch-NN: claim`, with trailers `Cloud-Run: codex/cloud-batch-NN`, `Cloud-Run-Id: <id>` and `Cloud-Base: <sha>`. The run then writes per-task status files `.agents/cloud-status/<id>.json`, using the same shape as the Claude cloud batches: task, status, summary, tests [{cmd, result}], head, base, utc, branch, blocker. It also keeps a batch file `.agents/cloud-status/batch-NN.json`. It ends with a commit carrying the trailer `Cloud-Done: codex/cloud-batch-NN`.

Result: `xq assign --executor codex-cloud --pasted --branch codex/cloud-batch-NN --id <id>` records that the user handed a queued task over. It moves the task to `running` with `pasted_at` and the branch. `xq cloud-collect --branch codex/cloud-batch-NN` then collects `codex-cloud` tasks from that branch's per-task status files, as it already does for `cloud` tasks. Work started before the claim protocol was added must still collect: a task with no status file is collected from its task-id commit prefix.

The hook treats a pasted codex-cloud task as running, not idle. A claim commit with no `Cloud-Done` after the configured stall time is reported once as stalled; an error status is never recorded automatically. `verify` and `merge` then work as for `cloud` tasks.

Constraints:
- generic: no ai_video_studio paths in code;
- tests first, in `tests/test_xq_codex_cloud.py` or a new `tests/test_xq_codex_cloud_pasted.py`;
- no change to the `--submit` path;
- update SKILL.md and the CHANGELOG;
- never print tokens.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/**` (the assign, cloud-collect and hook code), the new or extended tests, `.claude/skills/executor-queue/SKILL.md`, `CHANGELOG.md`, notes `xq-codex-cloud-pasted-notes.md`
Checks: `python3 -m pytest -q tests/test_xq_codex_cloud.py tests/test_xq_codex_cloud_pasted.py`; then `python3 -m pytest -q` (the full suite) once at the end
Notes: `xq-codex-cloud-pasted-notes.md`
