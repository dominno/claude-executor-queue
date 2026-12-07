# xq-codex-cloud-pasted notes

## Changed
- `adapters/codex_cloud_batch.py` (new): reads a pasted run's branch. It finds the claim (`Cloud-Run`/`Cloud-Run-Id`/`Cloud-Base` trailers in the last message paragraph) and `Cloud-Done` among the commits the branch adds to main (`merge-base`..branch). `PastedCollection` imports only the status files that base..branch changes, so earlier batches' merged reports are never read. The batch file `batch-NN.json` is hashed and is not a task. In a run without a claim commit, a task with no status file falls back to the newest commit whose subject starts with the id (a claimed run needs every status file; see Review fixes). That commit must change more than status files, and `a` never matches `a-b`. Collection is atomic: any PROBLEM records nothing (exit 1). The module also holds `pasted_reviewed_statuses` (verify) and `pasted_status_only` (merge).
- `adapters/codex_cloud.py`: `prepare_pasted_assign` refuses worktree/job/prompt/follows/read-only, a branch outside `codex/`, an unrecorded id, and a task that is not queued codex-cloud (`pasted_refusal`, repeated under the ledger lock). When `--brief` is omitted it reuses the queued task's brief and note. `pastes`, `pasted_branch_prefix`, `hook_problems` (the stall report) and `pasted_hint` were added for poll. For pasted tasks `verify_delivery` and `check_verified_head` behave as for cloud, `scope_paths` returns None (as for cloud), and `reviewed_hits` and `split_status_commits` exempt the batch's data files. Slot checks are skipped for `--pasted`. `CODEX_CLOUD` now lives in `codex_cloud_batch` (conftest requires one home per name), and `codex_cloud` re-exports it.
- `adapters/codex_cloud_diff.py`: `codex-cloud-collect` and `-apply` refuse pasted tasks and point to `cloud-collect`.
- `cli/commands/setup.py`: `cmd_assign` routes `--pasted`/`--branch` to `record_pasted`. `--brief` is no longer an argparse requirement, but `cmd_assign` refuses a missing brief unless `--pasted` is given.
- `cli/parser.py`: `assign --pasted --branch`; the help for `cloud-collect --branch` mentions `codex/`.
- `cli/commands/executors.py`: `cloud-collect --branch <prefix>...` goes to the adapter that declares that prefix.
- `cli/commands/read.py`: the hook collects `adapter.hook_problems` and leaves the ids those return out of the generic stale-running check.
- `core/config.py`: `codex_cloud.stall_after` is a duration, default `4h`.
- `port/adapter.py`: interface additions (`pastes`, `pasted_branch_prefix`, `prepare_paste`, `collect_pasted`, `hook_problems`).
- Docs: SKILL.md (one sentence added to an existing line; still 125 lines), `references/codex-cloud.md` ("Pasted batches"), `references/configuration.md`, CHANGELOG (Unreleased/Added).
- `tests/test_xq_codex_cloud_pasted.py`: 39 cases. All failed before the change, except the invalid-config and missing-brief cases.

## Design decisions
- `--pasted` is recorded as a non-queued assign event: the same promotion as other executors. The Codex Cloud id stays reserved, so a later `--submit` with that id is refused. The `--submit` path is unchanged.
- The submit slot (`limits.codex-cloud`) is not checked for `--pasted`. One pasted batch has several tasks, and the run already happened.
- With a claim commit, nothing is collected before `Cloud-Done`, so the batch is read whole. Before that, collect records only the claim (`cloud_claim`, `cloud_claim_at`, `cloud_run_id`) on the running tasks with a `seen` row. A run with no claim (batch 02) is collected at any time, from status files when present, else from task-id commit prefixes. A task with neither stays running (`PENDING`). After Cloud-Done a missing task is `MISSING` (a PROBLEM).
- The hook reads only the ledger, never the network. The stall clock starts at the recorded claim time (written by cloud-collect), else at `pasted_at`. The report is made once per run (branch and earliest `pasted_at`), through a private stamp in `.agents/review/codex-cloud/`. An `ack` that is still active suppresses it. Nothing is ever recorded as failed.
- Collection is routed by branch prefix (`codex/`), declared on the adapter, not by an executor branch in the CLI. `--discover` and `--batch` are refused for a `codex/` branch.
- After collect the task's `base` is the `Cloud-Base` (legacy: the fork point from main). verify and sensitive-path review use that base.

## Tests
- `python3 -m pytest -q tests/test_xq_codex_cloud.py tests/test_xq_codex_cloud_pasted.py tests/test_architecture.py tests/test_skill_layout.py`: 175 passed.
- `python3 -m pytest -q` (full suite, once, serial): 1348 passed in 22 min 28 s.

## Limits
- `cloud-collect --discover` still lists only `claude/*`. A pasted batch is collected with `--branch`.
- `status --open` still shows STALE for a long pasted run (only the hook exempts it).
- In a legacy run (no claim), a task collected by prefix while the run is still going may record an early head. Verify can pass a descendant `--head`.

## Review fixes (review of 53f51c1)
- Finding 1 (important, fixed): under the claim protocol a task with no status file after `Cloud-Done` is `MISSING` (a PROBLEM, nothing recorded); the task-id commit fallback runs only when the run has no claim commit. `test_claim_protocol_falls_back_to_the_prefix_after_cloud_done` became `test_claim_protocol_never_falls_back_to_the_prefix`.
- Finding 2 (important test gap, fixed): `test_pasted_refuses_a_queued_task_of_another_executor` (codex and agy queued tasks pasted as codex-cloud are refused with `executor <name>` and stay queued). Mutation M2 (dropping the executor check) now fails 3 tests.
- Finding 3 (nit, fixed): `pasted_refusal` runs again in `check_assign_artifacts` under the ledger lock when `--pasted` is set. Test: `test_pasted_rechecks_the_task_under_the_ledger_lock` (prepare patched out).
- Finding 4 (nit, fixed by refusing): `--pasted` with an unrecorded id is refused, with or without `--brief` ("queue it first"). `--brief` still replaces the queued task's brief (`test_pasted_brief_overrides_the_queued_brief`). `test_pasted_records_a_new_id_with_a_brief` became `test_pasted_refuses_an_unrecorded_id`.
- Finding 5 (nit, fixed in part): the stall stamp is keyed on the branch and the earliest `pasted_at`, so a run reported unclaimed is not reported again once a claim is collected (`test_hook_reports_a_run_once_even_after_its_claim_is_collected`). Not changed: when the stamp cannot be written the hook warns and reports again on each call; that stays loud on purpose rather than going silent.
- Finding 6 (nit, rejected): exempting a batch file only when its hash equals the recorded `cloud_batch_sha256` would refuse legitimate runs. The run "keeps" the batch file (the brief), so it is updated during the run and its content at an earlier task's head differs from the final hash cloud-collect records; every earlier task would then need `ack-sensitive`. The batch file is data xq only hashes (a regular JSON file within REPORT_MAX_BYTES, under `.agents/cloud-status/`), never config or code, so the exemption stays as is.
- Finding 7 (nit, fixed): a status file that appears for a task collected from its commit prefix prints `CHANGED <id>` with the reported status (escaped, truncated); nothing is recorded and the line does not block the rest of the branch (`test_status_file_after_a_prefix_collection_is_reported`).
- Finding 8 (nit, fixed): `pasted_status_only` takes the pasted tasks' branches; an empty commit counts as a status commit only when its `Cloud-Done`/`Cloud-Run` value names one of them (`test_merge_refuses_an_empty_commit_naming_another_branch`).
- Docs: `references/codex-cloud.md` (Pasted batches) and the CHANGELOG entry follow these changes; SKILL.md already scoped the prefix fallback to runs without a claim commit and needed no change.
