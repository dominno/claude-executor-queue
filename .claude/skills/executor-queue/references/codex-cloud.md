# Codex Cloud tasks (`codex-cloud`)

`xq.py` means the installed helper. `codex-cloud` runs one brief as a [Codex Cloud](https://chatgpt.com/codex) task
through the Codex CLI (`codex exec --cloud`, codex 0.175 or later; that release removed `codex cloud` and
`codex apply`). The task pushes its work to the branch `codex/xq-<id>`. xq fetches it as a diff that the lead collects,
inspects, applies in a worktree at the recorded base, commits and verifies like any other delivery.

**`assign --submit` submits the task itself**. The thread id exists only in the output of the submitting command, so xq
records the assignment and a `cloud_submit_started` row first (the receipts), then runs `codex exec --cloud --json` and
records the thread id as soon as it is printed. Without `--submit`, `assign` only records the task as queued backlog and
prints the submit command. xq itself commits, pushes and merges nothing; the cloud task is told to push only its
delivery branch.

| | `codex` | `codex-cloud` | `cloud` |
| --- | --- | --- | --- |
| Where it runs | your machine, a Git worktree | Codex Cloud, the pushed GitHub repository | Claude Code on the web |
| Who starts it | you (companion `task`) | `xq.py assign --submit` (`codex exec --cloud`) | you (the `/goal` envelope) or `xq.py cloud-envelope --submit` (`claude --cloud`) |
| Delivery | a commit in the worktree | branch `codex/xq-<id>`, which you collect as a diff and apply | commits on a `claude/` branch |
| Refresh | `poll` | `poll --id` / `poll --executor codex-cloud` | `cloud-collect` |

## Setup

The owner does these steps once; xq only checks them. Follow the complete
[environment setup guide](codex-cloud-setup.md), including publishing and the web diagnostic, before wiring xq.

1. Install and sign in to the Codex CLI with a ChatGPT account that has Codex Cloud: `npm install -g @openai/codex`,
   then `codex login`.
2. In Codex web, connect GitHub (the Codex connector needs access to this repository) and create an **environment**
   for the repository:
   - a **setup script** that installs what the brief's checks need (for example `python -m pip install pytest`);
   - internet access off, or limited to the package registries the setup needs;
   - **no secrets by default**; follow the [variables and secrets policy](codex-cloud-setup.md#variables-and-secrets)
     for narrowly scoped exceptions and non-secret path variables.
   - permission to push branches (the task delivers on `codex/xq-<id>`).
3. Optional settings in the project's `.agents/config.json`:

   ```json
   {"codex_cloud": {"env": "asenvcfg_<id>"}, "limits": {"codex-cloud": 1}}
   ```

   | Key | Default | Meaning |
   | --- | --- | --- |
   | `codex_cloud.env` | unset: Codex infers the environment from origin | Environment **id** (starts with `asenvcfg_`) passed as `--env`. The CLI fails on a name, so xq warns about any other value and does not pass it. |
   | `codex_cloud.attempts` | `1` | Kept for old configs. `codex exec --cloud` has no best-of-N, so a submission with more than 1 is refused. |
   | `codex_cloud.branch` | config `main`, else `origin/HEAD` | Branch the brief must be pushed on. Codex Cloud always starts from the default branch, so a submission is refused when this is not origin's default branch. |
   | `codex_cloud.max_file_bytes` | `1048576` | `codex-cloud-collect` refuses a file that adds more bytes. |
   | `limits.codex-cloud` | `1` | Running codex-cloud tasks allowed at once (ledger count; never a local Codex slot). |

4. Check it: `python3 "$xq" doctor --need codex-cloud` checks the codex version (0.175 or later), that
   `codex exec --help` lists `--cloud`, and the configured values. It never contacts Codex Cloud, because the CLI has
   no free query: whether the environment works shows only in a run.

## Diagnose the environment before a first task

Run `xq.py doctor --need codex-cloud`. An environment id (`asenvcfg_...`) or no value passes, a name is a `WARN`, and a `ccarenv_` instance id or any URL is `MISSING`. If a submission finds no environment, follow the [troubleshooting steps](codex-cloud-setup.md#troubleshooting): same workspace login as Codex web, a published environment, the right `CODEX_HOME`.

Generate a diagnostic prompt with `xq.py codex-cloud-smoke` or `xq.py codex-cloud-smoke --out .agents/review/project-smoke.prompt.md`. This only writes and prints the prompt path; it does not submit a task, inspect secret values or record a ledger event. Review it and run it manually in the intended cloud environment. It requests one PASS/FAIL table and forbids edits, commits, pushes and PRs.

Optional `.agents/config.json` settings:

```json
{
  "codex_cloud": {
    "env": "asenvcfg_<id>",
    "smoke": {
      "commands": ["python --version"],
      "required_env": ["PROJECT_MODE"],
      "forbidden_env_patterns": ["_API_KEY", "_TOKEN", "_SECRET"],
      "reachable_urls": ["https://example.com/"],
      "blocked_urls": ["https://blocked.example.com/"]
    }
  }
}
```

All five smoke fields are lists of nonempty strings; unknown fields are refused. URLs must use HTTPS and cannot embed credentials. Omitted command, required-name and URL lists default to empty; omitted forbidden patterns default to `["_API_KEY", "_TOKEN", "_SECRET"]`. Forbidden patterns are case-sensitive literal substrings of variable names, with no matches expected; an explicit empty list disables this scan. Required variables are reported only as set/missing, never by value. Any HTTP response code counts as reachable, including 3xx, 4xx and 5xx; probes send no credentials and follow no redirects. Blocked URLs expect network-policy blocking; ambiguous DNS/TLS/timeout errors fail rather than proving the policy. Configured commands must be read-only and must not disclose secrets; unsafe commands are skipped with FAIL. The final `git status --short` must be empty.

## What Codex Cloud sees

- The **pushed** repository at the tip of origin's default branch, set up by the environment's setup script. It cannot
  see local commits that are not pushed, uncommitted or untracked files, ignored files, the xq ledger, or local
  credentials.
- The **prompt**: the brief composed with `context_files` exactly as `compose` does (each file between xq
  delimiters, then the brief), then xq's delivery section. It is sent as the `codex exec --cloud` argument, so it
  leaves your machine; keep it under 100000 bytes and keep confidential text out of the brief and context files.
- Whatever the environment's network policy allows.

The **delivery section** asks the task to start from the pinned base commit, commit with the task id in the message,
push only `codex/xq-<id>` (never the default branch, no force-push, no pull request), and end its final answer with one
line: `XQ-RESULT: {"status":"done|failed|blocked","head":"<sha or null>","summary":"..."}`. These are instructions to an
agent, not a permission: protect the default branch on GitHub.

Its work comes back as an untrusted diff: xq never applies it on its own.

## Flow

```sh
root=$(git rev-parse --show-toplevel)
xq="$root/.claude/skills/executor-queue/scripts/xq.py"
id=greet-01                                   # a fresh id for every submission, retries included

# 1. Brief: one Result:, final ## Acceptance; commit and push it with the user's approval (cloud.md step 2 lists
#    the outgoing-commit checks).
python3 "$xq" brief-lint --brief ".agents/briefs/$id.md"

# 2. Preview: the exact codex exec --cloud command and the composed prompt file; records and submits nothing.
python3 "$xq" assign --id "$id" --executor codex-cloud --brief ".agents/briefs/$id.md" --dry-run

# 3. Submit: checks, pins the pushed base, records the assignment and cloud_submit_started, then runs
#    codex exec --cloud. It can take about 3 minutes: give the calling tool a longer timeout.
#    (Without --submit, assign records the task as queued and prints this command.)
python3 "$xq" assign --id "$id" --executor codex-cloud --brief ".agents/briefs/$id.md" --submit

# 4. Refresh (network): running, done, failed, or a PROBLEM for anything unclear.
python3 "$xq" poll --id "$id" --wait --timeout 9m

# 5. Fetch the delivery branch and save its untrusted diff; inspect it before anything runs.
python3 "$xq" codex-cloud-collect --id "$id"

# 6. Apply it in a worktree at the recorded base (staged, not committed).
python3 "$xq" codex-cloud-apply --id "$id" [--worktree /abs/path]

# 7. Review, run the brief's checks yourself, commit the named files, verify with a different reader.
wt=$(python3 "$xq" status --id "$id" --field worktree)
git -C "$wt" diff --cached
git -C "$wt" commit -m "$id: <summary>"
python3 "$xq" verify --id "$id" --by <reader> --verdict pass --head "$(git -C "$wt" rev-parse HEAD)" \
  --evidence '<checks you ran and what they showed>'

# 8. With approval, merge and record it.
git merge --no-ff "$(git -C "$wt" rev-parse --abbrev-ref HEAD)"
python3 "$xq" merge --id "$id" --commit "$(git rev-parse HEAD)"
```

### assign

Submission is explicit: only `assign --submit` contacts Codex Cloud. Without it (or with `--queued`) the task is
recorded as queued backlog and the exact submit command is printed; promoting a queued task without `--submit` never
submits it. `--submit --queued` is refused.

Before the ledger lock, `assign --submit` refuses `--worktree`, `--job`, `--prompt`, `--follows` and `--read-only`,
`codex_cloud.attempts` above 1, a `codex_cloud.branch` that is not origin's default branch, an id whose delivery branch
`codex/xq-<id>` already exists on origin, and an id that was ever submitted to Codex Cloud (`--force` does not change
that; queued entries were never submitted). It fetches `origin/<branch>` and requires the brief there to have the local bytes (the same
check as `cloud-envelope`), prints brief-lint findings as warnings when the project configures no `brief_lint`, and
writes the composed prompt to `.agents/review/codex-cloud/<id>.prompt.md`. Under the lock it applies the normal assign
checks plus the `limits.codex-cloud` slot count, and records `base` (the fetched commit), `branch`, `env`, `prompt` and
`prompt_sha256`.

Then, under the lock, it checks the task is recorded and unsubmitted and writes a `seen` row with
`cloud_submit_started` (the receipt that a call is about to happen), and only then runs
`codex exec --cloud [--env <id>] --json -- <prompt>` with an empty stdin (the prompt's sha256 is re-checked first). It
reads the JSONL output as it arrives and records `job` (the thread id) at the `thread.started` event, so a crash cannot
lose it. Once the turn started and its first item completed, or after 150 s, xq ends its local client. **That does not
stop the remote turn**: the task goes on in Codex Cloud. It saves stdout, stderr and the exit code to
`.agents/review/codex-cloud/<id>.exec.txt`, and records `cloud_exec_exit`, `cloud_exec_ended` (`exit`, `stopped` or
`timeout`), `cloud_exec_output`, `cloud_exec_sha256` and a short excerpt. That record is written even when the task
changed meanwhile.

`assign` prints `PROBLEM` and exits 1 when the output has no single thread id, shows no started turn or a failed one,
or `codex` exits nonzero. With a recorded thread id, `poll --id <id>` still asks that thread. Without one a task may
still exist: look in Codex web. Never submit the same id again: record
`finish --id <id> --status failed --summary "<what happened>"`, close it, and assign a fresh id.

`assign --queued` (or `assign` alone) records backlog; `assign ... --submit` submits it later.

### poll

The CLI has no status command. `poll --id <id>` and `poll --executor codex-cloud` run
`codex exec resume --cloud --json <thread> "<status question>"` for running tasks, asking only to repeat the
`XQ-RESULT` line, and save the output to `.agents/review/codex-cloud/<id>.poll.txt`. While the task works, Codex refuses
the question and nothing is sent, so polling a working task is free; **asking an idle thread costs one short turn**. An
answer that the submission itself saw, or that an earlier poll kept, is used without asking again. Plain `poll` (no
`--id`, no `--executor`) does not contact Codex Cloud.

| Answer | Recorded |
| --- | --- |
| `remote thread already has an active turn` | running (a `seen` heartbeat on the first one) |
| `XQ-RESULT` with `done`, and origin's `codex/xq-<id>` is at exactly the reported head | `finish --status done` with `cloud_branch` and `cloud_head` |
| `XQ-RESULT` with `done`, but the branch is missing or at another commit | observation `unavailable` or `unknown`, `PROBLEM`, exit 1; the answer is kept and the next poll only checks origin again |
| `XQ-RESULT` with `failed` or `blocked` | `finish --status failed` with the reason |
| anything else, nothing, several results, another thread id | observation `unknown` (or `unavailable` on a nonzero exit), `PROBLEM`, exit 1; never done |

Tasks submitted through the removed `codex cloud exec` have no thread id: `poll` reports a `PROBLEM`; check them in
Codex web and record `finish` yourself.

Running tasks go stale after 4 hours without a status change, like Codex jobs: `ack --id <id> --hours N`.

### codex-cloud-collect

For a done task, fetches `codex/xq-<id>` from origin, refuses it when its head is no longer the reported one or does not
descend from the recorded base, and takes `git diff --binary <base> <head>` (independent of your diff configuration).
It saves the diff to `.agents/review/codex-cloud/<id>.diff` and records its sha256, its head (`cloud_diff_head`), its
changed paths, its problems and its sensitive paths. Once a collected diff was applied, collecting again needs `--recollect` (the next pass then needs
the new diff applied).

**Git is the parser of record.** The exact bytes also go to `git apply --numstat --summary -z -` (which writes
nothing), and git's reading must agree with xq's: any path git would change that xq did not parse, any parsed path git
would not change (rename and copy sources aside), any symlink or submodule-pointer mode in whatever form git accepts
(`0120000`, extra spaces, `20120000`, mode changes), any unsafe path and a diff git cannot parse are problems. Text
before the first `diff --git` header is a problem too, because git would apply a plain `---`/`+++` patch hidden there. It prints `WARN SENSITIVE` lines for the same rules `cloud-collect` and `verify` use (agent
instructions, manifests, lockfiles, hooks, CI, `.agents/` files, ...). These are **problems** that block applying:
symlinks (mode 120000), submodule pointers (mode 160000), absolute paths, `..` or `.git` path parts, a file adding more
than `codex_cloud.max_file_bytes`, a binary change without patch data, and an empty diff. The diff is never applied
here; with problems it stays on disk for inspection and the command exits 1.

### codex-cloud-apply

Reads the saved diff once, refuses it unless its sha256 still matches the record, and checks those same bytes again
(xq's and git's parse). It then creates a **fresh** worktree at the recorded base (`--worktree <absolute path>`, else
`worktree.dir/<id>`) on branch `worktree.branch_prefix + <id>`: an existing path is refused, and so is the primary
checkout. It runs `git apply --3way -` there with the hashed bytes on stdin (no second read of the file), hooks and
fsmonitor disabled, and a 900 s limit. Afterwards `git diff --cached --raw <base>` must show no symlink or submodule
mode and no path outside the collected diff. Only then is the worktree recorded with `cloud_applied_sha256`. On any
failure the worktree is left for inspection and nothing is recorded. The result is staged, not committed.

### verify and merge

The maker is `codex-cloud`: `--by` must name another reader (executor names are refused), preferably from another
model family, for example a Claude reader for this OpenAI-made diff. A pass needs `--head` (the commit you made of the
applied diff), a clean collected diff that `codex-cloud-apply` applied (`cloud_applied_sha256` equal to the collected
sha256, with its worktree recorded), and a head that descends from the recorded base and moves past it. It lists
`WARN SENSITIVE` paths for base..head plus uncommitted, untracked and ignored files in the worktree, and `WARN SCOPE`
paths outside the brief's `Files:`, exactly as for Codex; `--ack-sensitive` and `--accept-scope` work the same. The
pass pins its head as the delivery, and `merge` requires that head.

A rejected attempt: `verify --verdict reject`, then `close --reason rejected`; the next attempt is a new brief run under
a fresh id.

## Pasted batches

When the user pastes a batch prompt into Codex web by hand (no `assign --submit`), xq records and collects the
run from the branch it pushes, `codex/cloud-batch-NN`:

```sh
# Each task of the batch was recorded as queued (assign without --submit). Record the hand-over:
python3 "$xq" assign --id <id> --executor codex-cloud --pasted --branch codex/cloud-batch-NN
# Later (network): fetch the branch and import the batch.
python3 "$xq" cloud-collect --branch codex/cloud-batch-NN
```

`assign --pasted` needs `--branch` (a `codex/` branch) and refuses `--submit`, `--dry-run`, `--queued`, `--worktree`,
`--job`, `--prompt`, `--follows` and `--read-only`. It moves a queued codex-cloud task to `running` with `pasted`,
`pasted_at` and `branch`, reusing the queued task's brief unless `--brief` replaces it. An id that is not recorded,
or a task of another executor or in another state, is refused (queue new work first with `assign` without
`--submit`); the check runs again under the ledger lock. It submits nothing and skips
the `limits.codex-cloud` slot check (the run already happened); the id stays reserved, so a later `--submit` with it
is refused. `poll` prints the collect command instead of asking a thread; `poll --wait`,
`codex-cloud-collect` and `codex-cloud-apply` refuse pasted tasks.

The batch protocol, read from the commits the branch adds to the default branch:

- a claim commit (`batch-NN: claim`) with the trailers `Cloud-Run: codex/cloud-batch-NN`, `Cloud-Run-Id: <id>` and
  `Cloud-Base: <sha>`; the base must be a commit the claim descends from;
- per task an implementation commit naming the task id, and `.agents/cloud-status/<id>.json` with the cloud report
  fields (`task`, `status` done|failed|blocked, `summary`, `tests` [{cmd, result}], `head`, `base`, `utc`, `branch`)
  plus an optional `blocker` (string or null), validated as for cloud reports;
- a batch file `.agents/cloud-status/batch-NN.json` (any JSON; its hash is recorded, it is not a task);
- a last commit with the trailer `Cloud-Done: codex/cloud-batch-NN`.

`cloud-collect --branch codex/...` (alone: `--discover` and `--batch` are refused) reads only status files the
branch changes, so reports merged from earlier batches are never read again. With a claim and no `Cloud-Done` it
collects nothing, records the claim (`cloud_claim`, `cloud_claim_at`, `cloud_run_id`) on the running tasks and
prints `WAITING` (and `STALLED` past `codex_cloud.stall_after`). After `Cloud-Done` it records one finish per task
with `head`, `base` (the Cloud-Base), `tests`, `report`, `report_sha256`, `branch` and `cloud_collected`
(`status-file`). With a claim, every pasted task on the branch needs its status file: a missing one is `MISSING`
(a problem), never a delivery. Runs pushed before the claim protocol (no claim commit) are collected at any time,
with the fork point from the default branch as base: from status files when present, else from the newest commit
whose subject starts with the task id (`cloud_collected: commit-prefix`, no tests); a task with neither stays running
(`PENDING`), or is `MISSING` once a `Cloud-Done` is pushed. A status file that appears later for a task collected
from its commit prefix prints `CHANGED <id>` (nothing recorded; review it before verifying). A status file of a
queued (not pasted) task, an invalid report, a bad Cloud-Base or a shared done head is a `PROBLEM`, and then nothing
is recorded (exit 1).

`verify` and `merge` then work as for cloud tasks: the recorded head needs no `--head`, a descendant head replaces
it, sibling reports cloud-collect recorded and batch files are not sensitive hits in later tasks' ranges, and
commits after the verified head that change only those files (or empty commits whose `Cloud-Done`/`Cloud-Run`
trailer names a pasted task's branch) are listed as status
commits instead of refusing the merge. There is no declared-Files scope check, as for cloud.

The Stop hook counts pasted tasks as running (not idle) and leaves them out of the generic stale check. When no
`Cloud-Done` was collected `codex_cloud.stall_after` (default `4h`) after the recorded claim commit (or after the
paste, when no claim was collected), it reports the run once as stalled (keyed on the branch and its earliest
paste, so a claim collected later does not report it again); a private stamp in `.agents/review/codex-cloud/` keeps
later hooks quiet, and a stamp that cannot be written warns and reports again. It never records a failure: check the
run in Codex web, then
collect or record `finish --status failed` yourself.

## Output parsers

The JSONL events were observed with codex-cli 0.179.0. The parsers live in
`scripts/executor_queue/adapters/codex_cloud_parse.py`; lines that are not JSON events are skipped:

- thread id: the UUID of the `thread.started` event;
- turn: `turn.started`, then `item.completed` items; `turn.failed` and `error` events are a failed turn;
- answer: the text of the last `agent_message` item with phase `final_answer`; its one `XQ-RESULT:` line must hold a
  JSON object with a known status, and `done` needs a full 40-character head.

When a later CLI changes the shape, compare the saved `.exec.txt` and `.poll.txt` files with these rules and adjust that
module and its tests.

## Limits

- Codex Cloud checks out the default branch's tip at submission time; the prompt tells it to start from the base xq
  pinned just before. A delivery that does not descend from that base is refused at collection.
- The diff is read as UTF-8 text (invalid bytes replaced): binary files apply only as Git binary patches.
- Ending xq or its local client does not stop a remote task: stop it in Codex web.
- Delivery branches stay on origin; delete them yourself after the merge.
- `doctor` cannot confirm what the environment's setup script installs or which secrets it holds; check that in
  Codex web.
