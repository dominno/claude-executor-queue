# codex-cloud notes

Owner's go (2026-12-03): "Możemy to przerobić jak trzeba". New executor `codex-cloud` in xq 3.12.0: Codex Cloud tasks
(`codex cloud exec/status/diff`, codex-cli 0.160.0) under the same ledger discipline as `codex`, `agy` and `cloud`.
Branch `codex-cloud` in worktree `claude-executor-queue-worktrees/codex-cloud`; nothing merged, pushed or installed.
No network and no real `codex cloud` call was made: the tests use a fake `codex` binary on PATH and a local bare
remote.

## Design choices

- **One adapter, three modules.** `adapters/codex_cloud.py` (`CodexCloudAdapter`: config, assign/submit, poll,
  doctor, verify/merge hooks), `adapters/codex_cloud_parse.py` (the two provisional output parsers, nothing else),
  `adapters/codex_cloud_diff.py` (diff inspection, `codex-cloud-collect`, `codex-cloud-apply`). CORE names no new
  executor logic; it gains `SLOT_LIMITS` (util), `occupies_slot` over it, and the `codex_cloud` config shape.
- **xq submits this executor itself, inside `assign`.** The task id exists only in `codex cloud exec` output, so
  "the lead launches, then assigns" would leave a window where a submitted task has no record. `assign` is split
  (`cli/commands/setup.py`): `cmd_assign` runs the adapter's `prepare_assign` before the ledger lock (fetch of
  `origin/<branch>`, pushed-brief check, compose), then the unchanged locked body (`record_assign`) writes the assign
  event (the receipt), then `submit` runs `codex cloud exec` outside the lock and always appends a `seen` row with
  the task id, exit code and raw-output path/sha256 (plain `append`, never dropped on a concurrent change). Two new
  adapter operations (`prepare_assign`, `submit`) and one capability (`submits`) in `port/adapter.py`; every other
  executor's assign path is unchanged. The README/`--help` statement "xq never starts executors" now names this one
  exception.
- **Fresh id per submission.** Any earlier non-queued `assign` of the id with executor `codex-cloud` refuses, before
  the lock and again under it, even with `--force` (queued entries were never submitted, so promotion works). A
  failed or unclear exec leaves the id reserved; the PROBLEM text says: check `codex cloud list --env`, `finish
  --status failed`, fresh id.
- **Compose exactly like Codex.** `compose_prompt` with config `context_files`, written to
  `.agents/review/codex-cloud/<id>.prompt.md`, recorded as `prompt`/`prompt_sha256`; the sha256 is re-checked before
  exec. Brief-lint findings print as warnings when the project has no `brief_lint` config (with one, the normal
  assign lint applies, including enforce). The prompt goes as one argv string after `--`, capped at 100000 bytes
  (Linux `MAX_ARG_STRLEN` is 128 KiB).
- **Pushed brief at the pinned base.** `cloud.pushed_envelope_base` was split into `pushed_brief_base` (fetch +
  blob compare, shared) plus the envelope's heading check. The recorded `base` is the commit fetched just before
  exec; `--branch` is always passed explicitly (config `codex_cloud.branch`, else config `main` / `origin/HEAD`).
- **Slots.** `limits.codex-cloud` (default 1) counts running codex-cloud tasks in the ledger only (no load, disk or
  process probe; there is no local process to probe). `assign` refuses beyond it unless `--force`. It is not in
  `LOCAL_EXECUTOR_LIMITS`, so `preflight --executor codex` never counts it, and `codex cloud ...` is now in
  `CODEX_NON_TASK` so the live-process count never treats a running `codex cloud exec/status/diff` as a local Codex
  job. The Stop hook uses `SLOT_LIMITS` for its idle slot count; `keep_busy`, `idle_alert_queued`, `paused` accept
  `codex-cloud`.
- **Poll.** Only explicit (`poll --id`, `poll --executor codex-cloud`): plain `poll` does not contact Codex Cloud
  (`polled = False`), since it is a network call. running -> `seen` heartbeat only when the status text changes
  (stale after 4 h like Codex; `ack`), ready -> `finish done` (summary names `codex-cloud-collect`), failed ->
  `finish failed`, anything else -> `observe unknown` (or `unavailable` on a nonzero exit without a clear state),
  PROBLEM, exit 1, never done. Closed-but-running tasks finish with `preserve_closed` like Codex.
- **Collect.** `codex-cloud-collect --id <id> [--attempt N]` (new command) needs a done task, saves the diff to
  `.agents/review/codex-cloud/<id>[.attemptN].diff` (already private: `init` excludes `/.agents/review/`), records
  `cloud_diff`, `cloud_diff_sha256`, paths, problems and sensitive paths (`seen` row via `append_checked`). The
  parser is hunk-count aware (a `--- a/x` line inside a hunk is content) and handles git and plain unified diffs,
  C-quoted paths, renames/copies and binary patches. Problems: mode 120000 (symlink), 160000 (submodule pointer),
  absolute / `..` / `.git` / control-character paths, a file adding more than `codex_cloud.max_file_bytes` (default
  1 MiB; binary patches use their `literal`/`delta` size), `Binary files ... differ` without data, empty diff.
  WARN SENSITIVE uses the shared `sensitive_path` rules. Never applies.
- **Apply.** `codex-cloud-apply --id <id> [--worktree <abs>]` (new command, under the ledger lock) re-checks the
  sha256 and refuses recorded problems; uses an existing checkout only when it is this repository's, clean and at
  the recorded base, else creates one at the base (`worktree.dir/<id>`, branch `worktree.branch_prefix + id`, via the
  new shared `core.worktree.task_worktree_target`, also used by `xq worktree`); runs `git apply --3way` with the
  hardened worktree Git config; records `worktree` and `cloud_applied_sha256`. Staged, never committed.
- **Verify/merge.** `codex-cloud` is in `INTEGRATING_EXECUTORS` and `EXECUTORS`, so the reader name check refuses
  `--by codex-cloud`, sensitive review runs over base..head plus the worktree's uncommitted/untracked/ignored files
  (Codex's `local_sensitive` and `scope_paths` are reused), and the task stays open until merged. A non-forced pass
  needs `--head`, a clean collected diff and a head past the base (`check_beyond_base` reused); it pins the head as
  the delivery, and `merge` requires that head.
- Version 3.12.0: the former **Unreleased** entries (merge cleanup, gate-commit) are released together with this one.

## Guesses until the first real run

- **`codex cloud exec` output**: assumed to contain a task link `https://chatgpt.com/codex/tasks/<id>` or a
  `task_...` token. Parser: one distinct link id, else one distinct `task_` token; otherwise no id (PROBLEM).
- **`codex cloud status` output**: assumed `[READY] <title>`-style line prefixes or a `status: <word>` line (a JSON
  `status` field and a one/two-word output are also accepted). Word lists in `CLOUD_STATUS_WORDS`. Unknown or
  conflicting words -> `unknown`, never done.
- Whether `exec` accepts `--` before QUERY (clap normally does) and whether a 100000-byte argument is accepted.
- Whether `codex cloud diff` without `--attempt` returns the selected/first attempt, and whether its output is a git
  diff with `index` lines (needed for `git apply --3way`'s fallback; a plain apply works without them).
- Where the owner finds the environment id (Codex web environment settings or the `codex cloud` TUI).
- `doctor --need codex-cloud` (online) probes with `codex cloud list --env <id> --limit 1 --json`.
All raw outputs are saved under `.agents/review/codex-cloud/` (`<id>.exec.txt`, `<id>.status.txt`, `<id>*.diff`);
adjust `adapters/codex_cloud_parse.py` and its parametrized tests after the pilot.

## Pilot: the lead's exact commands

After the owner connects GitHub, creates the environment (setup script, restricted network, no secrets) and this
branch is merged and installed:

```sh
root=$(git rev-parse --show-toplevel)
xq="$root/.claude/skills/executor-queue/scripts/xq.py"     # the installed helper path
# .agents/config.json: add {"codex_cloud": {"env": "<environment id>", "attempts": 1, "branch": "main"}}
python3 "$xq" doctor --offline --need codex-cloud
python3 "$xq" doctor --need codex-cloud                     # network: codex cloud list --env <id> --limit 1 --json
id=cc-pilot-01
# write .agents/briefs/$id.md (one Result:, final ## Acceptance), then:
python3 "$xq" brief-lint --brief ".agents/briefs/$id.md"
git add ".agents/briefs/$id.md" && git commit -m "Brief $id"
git log --stat origin/main..HEAD                            # inspect outgoing commits; push only with the owner's go
git push origin main
python3 "$xq" assign --id "$id" --executor codex-cloud --brief ".agents/briefs/$id.md" --dry-run
python3 "$xq" assign --id "$id" --executor codex-cloud --brief ".agents/briefs/$id.md" --submit
cat ".agents/review/codex-cloud/$id.exec.txt"               # compare with the parser's assumptions
python3 "$xq" poll --id "$id" --wait --timeout 9m           # repeat on exit 3
cat ".agents/review/codex-cloud/$id.status.txt"
python3 "$xq" codex-cloud-collect --id "$id"
python3 "$xq" codex-cloud-apply --id "$id"
wt=$(python3 "$xq" status --id "$id" --field worktree)
git -C "$wt" diff --cached                                  # review; run the brief's checks yourself
git -C "$wt" commit -m "$id: <summary>"
python3 "$xq" verify --id "$id" --by <reader> --verdict pass --head "$(git -C "$wt" rev-parse HEAD)" --evidence "..."
git merge --no-ff "$(git -C "$wt" rev-parse --abbrev-ref HEAD)"
python3 "$xq" merge --id "$id" --commit "$(git rev-parse HEAD)"
```

## Tests

- **Red run first.** `tests/test_xq_codex_cloud.py` was written before any implementation. Run against the
  unchanged code (`python3 -m pytest -q tests/test_xq_codex_cloud.py`), it gave **52 failed, 0 passed**: the
  executor was not a valid `--executor` choice, the `codex_cloud`/`limits.codex-cloud` config was not validated,
  there were no parsers, commands or adapter, and `codex cloud exec` counted as a live local Codex process.
  Afterwards two assertions were corrected as test bugs, not code bugs: `git status` saw the fixture's own untracked
  config, and the doctor test needed `xq init`. One status-parser case changed from "unknown" to "ready", because only
  a `[WORD]` at the start of a line is a status (`[READY] [ERROR] handler title` means READY with that title), and a
  real two-line conflict case was added. A doctor test was added after the first green run.
- **Final suite:** `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests` gave
  **1162 passed in 1053 s**. Of these, 63 are in `test_xq_codex_cloud.py`; the architecture, layout, size and
  version-agreement tests also pass. `git diff --check` is clean. The repository has no separate lint or type
  checker. CI runs pytest on 3.8/3.12, Windows, and the Skills CLI install smoke test, which was not run here
  (it needs npx and the network).
- Not run: any real `codex cloud` call, the Skills CLI smoke test (`npx skills add ... --list`), the Windows job,
  and RELEASING steps 4 to 6 (scratch install, push, install from GitHub).

## Open questions

1. The exec and status output formats (see above). After the pilot, adjust `codex_cloud_parse.py` if needed.
2. Can `codex cloud exec` read QUERY from stdin? That would lift the 100000-byte argv cap. `--help` does not say.
3. (Decided by the lead in the review round, D1: submission needs an explicit `assign --submit`.)
4. The default `limits.codex-cloud` is 1. Should it be higher once the pilot passes?
5. (Fixed in the review round, I5: the hint now says `--head <sha>`.)
6. If `codex cloud diff` prints a banner before the first `diff --git`, collect now refuses it (B2). The pilot shows
   whether that happens. If it does, strip a known banner explicitly rather than accepting any preamble.

## Review fixes (2026-12-04)

An independent review returned "fix first". Its probes (`scratchpad/cc-review/tests/test_probe_review.py`) were
turned into real tests in the "review fixes" section of `tests/test_xq_codex_cloud.py`.

**Red run first.** At f1d3a6e, before any fix, `tests/test_xq_codex_cloud.py` gave **47 failed, 31 passed**. All
24 new review-fix tests failed. The other 23 failures were existing tests now passing the D1 flag `--submit`, which
that version did not know.

- **B1, symlinks and submodule pointers passed collect.** Git is now the parser of record:
  `git apply --numstat --summary -z -` runs on the exact bytes and writes nothing (`git_patch_findings`). Any mode
  whose file-type bits are 120000 or 160000 in git's summary is a problem, in every form git accepts: `0120000`, two
  spaces, a trailing space, `20120000`, a mode change. So is an unsafe path or an unparsable diff. Git's path set must
  match xq's: a path git would change that xq did not parse is a problem, and so is the reverse, except rename and
  copy sources (git's numstat names only the new path). After applying, `git diff --cached --raw -z --no-renames
  <base>` in the new worktree must show no symlink or submodule mode and no path outside the collected set
  (`staged_problems`); otherwise apply fails and records nothing. Tests: 9 variants (4 symlink, 4 submodule, 1 mode
  change), plus a test that defeats both parsers by monkeypatching and still fails at the staged check.
- **B2, a plain ---/+++ section before the first `diff --git` was ignored.** The path-set comparison closes it, and
  any non-blank text before the first `diff --git` header is now a problem. Tests: hidden section and preamble.
- **I1.** `codex-cloud-apply` refuses the primary checkout (`same_worktree`) with an explicit message.
- **I2, time-of-check/time-of-use.** The diff is read once, hashed and checked by both parsers. The same bytes go to
  `git apply --3way -` on stdin through the new `runner.run_input` (exact bytes, no newline translation); the file is
  never read again. The test swaps the file after the hash; the applied content stays the hashed one.
- **I3.** A non-forced pass needs `cloud_applied_sha256 == cloud_diff_sha256` and a recorded worktree, as well as the
  head past the base. Collect refuses once a diff was applied unless `--recollect` is given.
- **I4.** `node codex.js <cloud|login|status|...>` gets the same `CODEX_NON_TASK` exclusions as the `codex`
  executable. This also fixes the older `codex.js login` miscount; a bare `node codex.js` still counts.
- **I5.** A new adapter capability, `verify_needs_head` (true for codex-cloud). The Stop hook prints ` --head <sha>`
  for it.
- **D1.** Submission is explicit. `assign --executor codex-cloud --submit` submits. Without `--submit` (or with
  `--queued`) the task is recorded as queued and the exact submit command is printed; promotion never submits
  implicitly. `--submit --queued` is refused, and `--submit`/`--dry-run` on other executors are refused. Before exec,
  `start_submission` checks under the ledger lock that the task is recorded and unsubmitted and appends a `seen` row
  with `cloud_submit_started` (receipt first; the test snapshots the ledger inside the fake exec). README, `--help`,
  SKILL.md, references/codex-cloud.md and the leftover "never launches" text (docs/images/architecture.svg title and
  text, references/codex.md, the README image alt text) are updated.
- **D2.** `runner.run` keeps the partial stdout/stderr on a timeout (a task id printed before a hang is still
  recorded, as a PROBLEM). Every `codex cloud` call gets an empty stdin (`stdin_null=True`). `status` and `diff` pass
  `--` before the task id, and the parser refuses ids starting with `-`. `codex_cloud.attempts` is capped at 4.
  `git apply` gets 900 s and runs only in a fresh worktree xq creates: an existing path is refused, and on failure
  that worktree is reported and kept for inspection, never the main checkout.

Probe `test_force_by_executor_name` (a `verify --force` naming an executor) is existing, documented behaviour for
every executor ("executor names require recorded `--force`"), so it is unchanged.

**After the fixes:** `tests/test_xq_codex_cloud.py` has 87 tests, all passing. The full suite
(`PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests`) gave **1186 passed in 1050 s**,
including the architecture tests (layers, function and module size, unique names) and the layout tests (SKILL.md is
124 lines). `git diff --check` is clean. Still not run: real `codex cloud` calls, the Skills CLI smoke test and the
Windows job.
