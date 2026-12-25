# executor-queue

[![Tests](https://github.com/dominno/claude-executor-queue/actions/workflows/test.yml/badge.svg)](https://github.com/dominno/claude-executor-queue/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**executor-queue records which coding agent delivered a change and which exact commit was independently reviewed.**
It works with Claude Code and Codex, agy or a cloud session. A review counts for one commit: when a new commit lands
after it, `xq merge` refuses to record the merge as reviewed.

[![A terminal in a toy repository. xq merge prints: merge 8dbbbca brings 1 commit from c772194 that is not part of verified head 5212ed7; review those commits, then verify again. A red label reads: refused, not recorded as reviewed. Click to watch the 58-second video.](docs/images/demo-refused.png)](https://youtu.be/-6PHFGerqA8)

▶ [Watch the 58-second real run on YouTube](https://youtu.be/-6PHFGerqA8) (Claude Code hands a task to Codex; xq refuses a merge that brings an unreviewed commit).

[Try it without an account](#try-it-without-an-account) · [Install](#install) · [Docs](#documentation)

## What it does, in one real run

Claude Code (the lead) hands a brief to Codex, a separate reader verifies commit `5212ed7`, then one more commit lands:

```text
$ xq launch --id slug-punctuation --brief .agents/briefs/slug-punctuation.md
launched slug-punctuation: codex job task-mxkxhm7u-dzejzc in ~/demo-worktrees/slug-punctuation
$ xq poll --id slug-punctuation --wait
slug-punctuation: done
$ xq verify --id slug-punctuation --by lead --verdict pass --head 5212ed7 --evidence '4 tests OK; diff read'
$ git -C ../demo-worktrees/slug-punctuation commit -am 'one more tweak after review'   # c772194
$ git merge --no-ff codex/slug-punctuation                                             # 8dbbbca
$ xq merge --id slug-punctuation --commit 8dbbbca
xq: merge 8dbbbca1b96d brings 1 commit(s) from c7721942fcc5 that are not part of verified head 5212ed7038a3:
c7721942fcc5 one more tweak after review; review those commits, then verify again
```

After the new commit is reviewed (`xq verify … --head c772194`), the same `xq merge` exits 0 and `xq status` shows
`verified_head: c772194…` and `replaced_head: 5212ed7…`.

**What it is not.** xq records and refuses ledger entries; it does not stop `git merge`, replace branch protection or
CI, or judge code quality. The optional `gate-commit` pre-commit hook can stop an unverified merge commit locally.
xq never sends files itself; an executor you launch sees what you give it (Codex: its worktree; agy: the files
you name; cloud: the pushed branch).

## Try it without an account

No Codex, no model call and no sign-in: you play the executor and commit by hand. You need Python 3.8+ and Git 2.31+;
nothing is installed:

```sh
git clone https://github.com/dominno/claude-executor-queue
mkdir xq-try && cd xq-try
XQ_SKILL=../claude-executor-queue/.claude/skills/executor-queue sh ../claude-executor-queue/docs/examples/try-no-model.sh
```

The [script](docs/examples/try-no-model.sh) creates a toy repository, records a task, commits a delivery,
verifies it, then adds a commit after the review and merges it. Expected last lines:

```text
--- xq merge (expected: refused) ---
xq: merge 2e1e84ff7160 brings 1 commit(s) from d96e5c8a0a5e that are not part of verified head 93090ae6c0a9: …
```

(Your SHAs differ.) Delete `xq-try`, `xq-try-worktrees` and the clone to remove everything it made.

## When to use it

- You let Codex, agy or a Claude Code web session change or review code, and you or Claude Code check the result
  before it is merged.
- You run several agents at once and want one ledger of what is running, done, verified and merged, shared by all Git
  worktrees.
- Not for: a single agent working in your own checkout, or enforcing review on a server (use branch protection).

## How it works

![You invoke the executor-queue skill in Claude Code or Codex. xq records the work, starts an executor only on an explicit xq.py launch (Codex) or --submit (codex-cloud, cloud), and keeps an append-only ledger shared by Git worktrees, configured in .agents/config.json.](docs/images/architecture.svg)

xq keeps an append-only JSONL ledger (`.agents/ledger.jsonl`). It starts an agent only when you ask: `xq.py launch`
creates a Codex task's worktree, checks capacity, composes the prompt, starts Codex and records the task in one step
(for agy it validates, queues, records and runs the review job), and `assign --executor codex-cloud --submit` submits
the task it has just recorded with `codex exec --cloud`. `cloud-envelope --submit --go "<your words>"` starts a Claude
Code web session with `claude --cloud`. Every other agent you launch yourself. If your project's AGENTS.md or CLAUDE.md already defines its own task queue, the skill follows that queue instead.

## Words used here

- **Executor**: the agent that does the work (Codex, Codex Cloud, agy, or a Claude Code web session).
- **Lead**: you, or the Claude Code session that delegates the work and later checks it.
- **Brief**: a Markdown task file in `.agents/briefs/`. It has one `Result:` line and ends with a `## Acceptance`
  section that lists `Files:`, `Checks:` and `Notes:`. [Example](.claude/skills/executor-queue/assets/codex-task.md)
- **Ledger**: the append-only JSONL log xq writes (`.agents/ledger.jsonl` by default). Every Git worktree of the
  project shares it.
- **Preflight**: a check that load, disk space and the number of running jobs allow one more launch.
- **Verify**: a reader other than the executor records a `pass`, `fixes` or `reject` verdict, with evidence,
  before anything is merged.

## Requirements

- Always: Claude Code or Codex, Python 3.8+ and Git 2.31+, in a Git checkout that has an initial commit.
- To install with the Skills CLI: Node.js 22.20+ with npm.
- Each executor has its own requirements; see [Choose an executor](#choose-an-executor).

## Install

Run the [Skills CLI](https://github.com/vercel-labs/skills) from the Git project where you want to use the skill:

```sh
npx skills add dominno/claude-executor-queue --skill executor-queue -a claude-code -a codex
```

Keep only the `-a` option for the agent you use. With both, the CLI stores one copy in
`.agents/skills/executor-queue` (Codex) and symlinks `.claude/skills/executor-queue` to it (Claude Code); add
`--copy` to give each agent an independent copy. Add `-g` to install for your user account (`~/.claude/skills`
and `~/.agents/skills`) and use the skill in every project. For a private repository give Git read access, and to
install without GitHub access or to try a local change, pass the absolute path of a clone instead:

```sh
npx skills add /path/to/claude-executor-queue --skill executor-queue -a claude-code -a codex
```

Updates, removal and moving from the old `install.sh` copy are covered in the
[installation guide](.claude/skills/executor-queue/references/installation.md).

Start a new session in the checkout and invoke the skill by name (it is never invoked automatically):
`/executor-queue` in Claude Code, `$executor-queue` in Codex.

```text
/executor-queue Initialize this project's task ledger and show open tasks.
```

A fresh ledger reports `no tasks`.

## Connect your executors

Connect only the executors you plan to use. Installing the tools and signing in are steps you take yourself; xq only
checks them. Every command below runs from your project checkout:

```sh
root=$(git rev-parse --show-toplevel)
xq="$root/.claude/skills/executor-queue/scripts/xq.py"   # Codex: .agents/skills/...; with -g: ~/.claude/skills/...
python3 "$xq" init
```

### Codex: code changes in a separate worktree

1. Install and sign in to the Codex CLI (needs Node.js):
   ```sh
   npm install -g @openai/codex
   codex login            # or: codex login --device-auth
   ```
2. Add the Codex plugin in Claude Code:
   ```text
   /plugin marketplace add openai/codex-plugin-cc
   /plugin install codex@openai-codex
   /codex:setup
   ```
3. Check it: `python3 "$xq" doctor --need codex` prints `OK Codex plugin` and `CC=<path>`, the path the
   [Codex quickstart](#quickstart-one-codex-task) uses. [Codex setup details](.claude/skills/executor-queue/references/codex.md#setup)

### agy: reviews of files you choose (Google Antigravity)

1. Install the agy CLI (macOS or Linux): `curl -fsSL https://antigravity.google/cli/install.sh | bash`. It goes to
   `~/.local/bin/agy`; check it with `agy --version`.
2. Sign in once: run `agy`, open the link it prints, sign in with your Google account, paste the code back into the
   terminal, then type `/exit`. `agy models` should now list models.
3. Install [agy-bridge](https://github.com/dominno/claude-agy-bridge), which checks every file before it is sent
   (needs Python 3.9+):
   ```sh
   npx skills add dominno/claude-agy-bridge --skill agy-bridge -a claude-code -a codex
   ```
4. Check it: `python3 "$xq" doctor --need agy` prints `OK agy-bridge: <path>` and `AGYB=<path>`, the path the
   [agy quickstart](#quickstart-one-agy-review) uses. [agy setup details](.claude/skills/executor-queue/references/agy.md#setup)

The files you choose for a review, and the task text, are sent to Google.

### Claude Code on the web: task batches in a remote session

1. Connect the repository in [Claude Code on the web](https://claude.ai/code) and set up its environment:
   dependencies, runtime versions, a restricted network policy and no secrets in environment settings.
2. Make sure `origin` is configured and you may push the branch that holds the briefs.
3. Check it: `python3 "$xq" doctor --need cloud`. [Cloud setup and recipes](.claude/skills/executor-queue/references/cloud.md)

### Codex Cloud: a brief run remotely, returned as a diff

1. Install and sign in to the Codex CLI, 0.175 or later (`npm install -g @openai/codex`, `codex login`), with a ChatGPT
   account that has Codex Cloud.
2. In Codex web, connect GitHub and create an environment for the repository: a setup script for the checks'
   dependencies, restricted internet access and no secrets in environment settings.
3. Only when the repository has several environments, put the id of one in `.agents/config.json`:
   `{"codex_cloud": {"env": "asenvcfg_<id>"}}`. Otherwise Codex infers it from origin.
4. Check it: `python3 "$xq" doctor --need codex-cloud`. Codex Cloud sees only the pushed default branch and the prompt
   xq composes, and delivers on a branch `codex/xq-<id>`. [Codex Cloud setup and flow](.claude/skills/executor-queue/references/codex-cloud.md)

## Quickstart: one Codex task

You can ask `/executor-queue` to do each step for you. The same steps, run directly, look like this. First
[connect Codex](#codex-code-changes-in-a-separate-worktree).

```sh
root=$(git rev-parse --show-toplevel)
xq="$root/.claude/skills/executor-queue/scripts/xq.py"   # Codex: .agents/skills/...; with -g: ~/.claude/skills/...
python3 "$xq" init
python3 "$xq" doctor --offline --need codex             # prints CC=<path to codex-companion.mjs>
CC='<path printed by doctor>'
branch=main                                               # your default branch

# 1. Write and check the brief
cp "${xq%/scripts/xq.py}/assets/codex-task.md" .agents/briefs/parser-empty-input.md   # then edit paths and checks
python3 "$xq" brief-lint --brief .agents/briefs/parser-empty-input.md

# 2. One step: own worktree, capacity check, composed prompt, Codex start, ledger record
python3 "$xq" launch --id parser-empty-input --brief .agents/briefs/parser-empty-input.md --dry-run   # the plan
python3 "$xq" launch --id parser-empty-input --brief .agents/briefs/parser-empty-input.md --effort medium
# prints: launched parser-empty-input: codex job <jobId> in <worktree>
wt="$(python3 "$xq" status --id parser-empty-input --field worktree)"

# 3. Wait for the actual result (repeat on exit 3)
python3 "$xq" poll --id parser-empty-input --wait

# 4. Review the diff, run the checks yourself, commit in the worktree, then verify
git -C "$wt" diff "$(python3 "$xq" status --id parser-empty-input --field review_base)"
python3 "$xq" verify --id parser-empty-input --by <your-name> --verdict pass \
  --head "$(git -C "$wt" rev-parse HEAD)" --evidence 'pytest tests/test_parser.py: 12 passed'

# 5. With approval, merge and record it
git merge --no-ff codex/parser-empty-input
python3 "$xq" merge --id parser-empty-input --commit "$(git rev-parse HEAD)"
```

`verify` prints `WARN SENSITIVE` (agent, hook, CI or manifest changes) and `WARN SCOPE` (paths outside the brief's
`Files:`) lines. Inspect them before you pass, and add `--ack-sensitive` when it asks for it. The full recipe,
including retries, fix loops, cleanup and the manual launch (`worktree`, `preflight`, `compose`, `node "$CC" task`,
`assign`) for custom launchers, is in [Codex tasks](.claude/skills/executor-queue/references/codex.md#tasks).

## Quickstart: one agy review

First [connect agy](#agy-reviews-of-files-you-choose-google-antigravity). A review sends the files you name to Google
and returns a text answer whose quotes the bridge checks against your files.

```sh
python3 "$xq" doctor --need agy                           # prints AGYB=<path to the bridge script>
AGYB='<path printed by doctor>'
printf '# review-parser\n\nResult: bugs in src/parser.py, each with a citation\n' > .agents/briefs/review-parser.md

# 1. Preview exactly what would be sent; nothing is sent
"$AGYB" dry-run --repo "$root" --file src/parser.py -- 'List bugs in parser.py, each with a citation.'

# 2. Check capacity, record the task, send it and record the bridge's exit code
python3 "$xq" preflight --executor agy
python3 "$xq" assign --id review-parser --executor agy --brief .agents/briefs/review-parser.md
"$AGYB" delegate --repo "$root" --timeout 8m --file src/parser.py --cite --require-verified \
  --out "$root/.agy-bridge/delegate/review-parser.md" -- 'List bugs in parser.py, each with a citation.'; rc=$?
python3 "$xq" agy-sync --delegate-exit "review-parser=$rc" --out "$root/.agy-bridge/delegate/review-parser.md"

# 3. Read the answer, check its claims yourself, then record your verdict in the bridge and in xq
"$AGYB" verdict --repo "$root" --job review-parser --verdict pass --by <your-name> \
  --evidence 'checked 3 quotes' --results-dir .agy-bridge/delegate
python3 "$xq" verify --id review-parser --by <your-name> --verdict pass --evidence 'checked 3 quotes'
```

`VERIFIED` next to a citation means the quoted text exists in your file, not that the claim is correct. Batches of
reviews, queued jobs and worktree reviews are in [agy review recipes](.claude/skills/executor-queue/references/agy.md).

### agy implementation jobs

agy-bridge can also edit an isolated snapshot and hand back a patch. `launch --implement` starts one from an
ordinary brief: the final `## Acceptance` `Files:` line becomes the files it sends (`--file`, `--glob`) and the folders
it may write (`--write-dir`), the brief text is the task, and the job id is recorded on the task. `poll` reads the
job's phase and records the finish without a manual step.

```sh
python3 "$xq" launch --executor agy --implement --id add-parser-test --brief .agents/briefs/add-parser-test.md --dry-run
python3 "$xq" launch --executor agy --implement --id add-parser-test --brief .agents/briefs/add-parser-test.md
python3 "$xq" poll --id add-parser-test --wait     # ready/verified: done; checks_failed/no_changes/timed_out: failed
"$AGYB" jobs patch <job> --raw                     # review it, then jobs apply <job> --sha256 <hash> in a worktree
```

Preflight also checks the agy model (config `agy.model`, `--model` or a job's `model`) against `agy models`, so a
removed model is refused before anything is sent. Details: [implementation jobs](.claude/skills/executor-queue/references/agy.md#implementation-jobs).

## Choose an executor

![Codex works in a Git worktree from a task brief, optionally with context files added by compose. agy-bridge reviews approved files. Claude Code on the web works from a pushed brief. Refresh the xq ledger explicitly with poll, agy-sync or cloud-collect.](docs/images/executor-paths.svg)

| If you need | Executor | Before you start ([how to connect](#connect-your-executors)) |
| --- | --- | --- |
| A code change in a separate Git worktree | [Codex](.claude/skills/executor-queue/references/codex.md) | Node.js, an authenticated Codex CLI and the Claude Code Codex plugin. |
| A review of specific files, or a patch from an isolated snapshot | [agy-bridge](.claude/skills/executor-queue/references/agy.md) | macOS or Linux, Python 3.9+, an authenticated Google Antigravity CLI and [agy-bridge](https://github.com/dominno/claude-agy-bridge) (installed as a skill or plugin) with queue and verdict support. |
| A task in a remote Claude Code session | [Claude Code on the web](.claude/skills/executor-queue/references/cloud.md) | A connected repository, a reviewed brief pushed to the approved branch, and the required build tools in the remote environment. |
| A code change made remotely by Codex, returned as a diff | [Codex Cloud](.claude/skills/executor-queue/references/codex-cloud.md) | An authenticated Codex CLI, a GitHub-connected repository with a Codex Cloud environment (no secrets), and the brief pushed to its branch. |

Check the local prerequisites with `python3 "$xq" doctor --offline --need codex`, replacing `codex` with `agy`,
`cloud` or `codex-cloud` as needed. Run `preflight` right before each Codex or agy launch; `assign --executor
codex-cloud` checks its own `limits.codex-cloud` slots.

## Follow one task

![Write a brief and check it with brief-lint; run preflight, start the executor and record it with assign; refresh or record the actual result; verify independently, then merge with approval and close.](docs/images/task-lifecycle.svg)

A task is `queued` (recorded, waiting for dispatch), then `running`, then `done`, `failed` or `blocked`.
A reader's verdict and an optional merge follow, and `close` retires an entry at any point.
[State diagram](.claude/skills/executor-queue/references/job-status.md#task-states). After the executor returns, inspect the full delivery before
you apply changes or run tests.

## Commands

All commands are `python3 "$xq" <command>`. Use `--help` on any of them for every flag.

| Purpose | Commands |
| --- | --- |
| Set up | `init` (create `.agents/`, exclude private state) · `doctor` (check tools and auth) · `import` (add an existing JSONL ledger as read-only history) |
| Plan | `brief-lint` (check a brief's shape) · `compose` (prepend `context_files` to a brief) · `preflight` (check capacity before a launch) |
| Record | `assign` (a launched or `--queued` task; `--submit` submits a codex-cloud task, `--dry-run` previews it) · `finish` (the actual result) · `cloud-envelope` (record a web batch and print its `/goal` message; `--submit --go "<words>"` starts the session, `--dry-run` previews it) |
| Refresh | `poll` (Codex jobs, agy artifacts and implementation jobs; codex-cloud only with `--id`/`--executor`; `--wait` blocks) · `agy-sync` (agy delegate results) · `cloud-collect` (web session reports) · `codex-cloud-collect` (save a Codex Cloud branch as a diff with its sha256) |
| Apply | `codex-cloud-apply` (`git apply -3` of a collected diff in a worktree at the recorded base; never commits) |
| Review | `status` (read the ledger; `--open`, `--json`) · `verify` (record a verdict) · `merge` (record an integration done in Git) |
| Maintain | `prune` (receipt and dry run; `--execute` removes safe idle worktrees) · `ack` (silence a long healthy job) · `pause` (pause hook checks for an executor) · `close` (retire an entry) · `hook` (Stop hook) |

Exit codes: 0 means success; 1 means refused, failed or a PROBLEM; 2 means a usage error, or the hook found work
that needs attention; 3 means `poll --wait` timed out.

## Force and reconciliation

`verify --force` and `merge --force` require `--reason "<text>"`: 1–300 printable
characters on one line, with non-whitespace content. For example, after reviewing a
rebased delivery: `verify --id task --by lead --verdict pass --head <sha>
--evidence "checks passed" --force --reason "Delivery rebased onto main; reviewed new head"`.
The explanation is recorded as `force_reason`, separately from review evidence, and
shown by `status --id <id>` and `events` (including JSON output).

Historical ledger entries remain valid. The Stop hook warns about forced verify or
merge events of the last 7 days (or with no readable time) missing `force_reason`,
including closed tasks; this warning never blocks stopping. `doctor` counts the older ones, which nobody can change
any more. Other commands' force behavior is unchanged.

## Configuration

Policy lives in an optional `.agents/config.json`. Every key has a default, so you can start without one.

```json
{"limits": {"codex": 2, "agy": 1}, "brief_lint": {"mode": "warn"}, "scope_check": "warn", "stale_base": "warn"}
```

Keys: `keep_busy`, `paused`, `limits`, `min_free_gb`, `max_load_per_cpu`, `main`, `context_files`, `brief_lint`,
`scope_check`, `stale_base`, `ledger`, `import_map` and `codex_cloud`. Each one is described in
[Configuration](.claude/skills/executor-queue/references/configuration.md).

`prune` configures safe worktree cleanup:

```json
{
  "prune": {
    "idle_hours": 12,
    "pressure_idle_hours": 1,
    "auto_on_pressure": false,
    "keep_file": ".agents/keep-worktrees.txt",
    "keep_if_command": ["python3", "scripts/keep-worktree.py"],
    "receipt_dir": ".agents/review/prune"
  }
}
```

Every key is optional; omit `keep_file` and `keep_if_command` when unused. Run `python3 "$xq" prune` to
see each decision, or add `--execute` to remove eligible worktrees with `git worktree remove`, without force
or branch deletion. `--min-idle-hours N` overrides the normal idle threshold. Each run writes a JSON receipt
including keeps, reasons, removal attempts and outcomes; the plan is saved before deletion. Failed removal
exits 1. Receipts default to the already-private `.agents/review/prune/` directory.

A worktree must have its HEAD reachable from the local integration branch (config `main`, origin/HEAD,
then the primary checkout's branch), be clean, and have both its creation and latest modification at least
the required hours ago. The age scan includes ignored files and Git worktree metadata; platforms without
birthtime conservatively use ctime. Prune keeps the primary checkout, locked/missing worktrees, nested
worktree parents, its own cwd and launch target, keep-list entries, and any tree with an active or unverified
ledger task. It also keeps all non-ignored untracked files, including duplicates, and detects tracked edits
hidden by index flags. Ignored scratch files can be removed with their worktree.

`keep_file` and `receipt_dir` are repository-relative. The keep file lists one absolute or primary-checkout-relative
worktree path per line; blank lines and lines starting with `#` are ignored. A missing/unreadable configured
keep file keeps all candidates. `keep_if_command` is an argv list or quoted command string run from the primary
checkout with the absolute worktree path appended. A nonzero exit, missing command or timeout keeps it.
Review these project commands like code; no shell is used. The process cwd check requires `lsof`; any failed
or incomplete safety probe keeps the worktree.

Below `min_free_gb` on either the repository or temp volume, only worktrees whose associated ledger tasks are
all verified and merged get the shorter `pressure_idle_hours` threshold. Git ancestry alone does not grant
the shorter idle period. With `auto_on_pressure: true`, `preflight` runs one execute pass, prints the removals
and new free space, then checks disk, load and executor slots again. It still refuses if capacity is insufficient.
Automatic cleanup is off unless explicitly enabled, and protects the `--worktree` about to launch.

## What gets shared

- **Local state.** Keep the ledger, lock, review exports and `.agy-bridge/` output out of Git; `xq init` adds the
  local exclusions. The exception is a ledger you move outside `.agents/` with config `ledger`: that one is
  project history you commit ([adopting](.claude/skills/executor-queue/references/adopting.md)). Review `.agents/config.json` before tracking it.
- **Codex.** Use a separate worktree and keep sensitive files out of scope. The brief's read boundary is an
  instruction, not OS isolation. [Worktree setup](.claude/skills/executor-queue/references/codex.md#tasks)
- **agy.** The bridge sends the approved nonconfidential files and the task to Google. Inspect the manifest before
  sending, and use a trusted host. [Manifest and result checks](.claude/skills/executor-queue/references/agy.md)
- **Codex Cloud.** The composed prompt (brief plus `context_files`) goes to OpenAI and the task runs on the pushed
  repository; keep secrets out of the environment settings. The returned diff is untrusted until you inspect, apply
  and verify it. [What Codex Cloud sees](.claude/skills/executor-queue/references/codex-cloud.md#what-codex-cloud-sees)
- **Web sessions.** Track the brief and result status files in Git. Review outgoing commits and confirm the push
  destination before authorizing publication. [Web session setup and push scope](.claude/skills/executor-queue/references/cloud.md)

## Documentation

- [New project setup: Codex + agy with Claude Code, step by step](.claude/skills/executor-queue/references/new-project.md)
- [Installation and direct CLI use](.claude/skills/executor-queue/references/installation.md)
- [Codex recipes](.claude/skills/executor-queue/references/codex.md): setup, tasks, preflight, brief lint, declared scope, stale base, context preamble
- [agy review recipes](.claude/skills/executor-queue/references/agy.md)
- [Cloud batch recipes](.claude/skills/executor-queue/references/cloud.md)
- [Codex Cloud tasks](.claude/skills/executor-queue/references/codex-cloud.md)
- [Task status, states and refresh](.claude/skills/executor-queue/references/job-status.md)
- [Configuration](.claude/skills/executor-queue/references/configuration.md)
- [Adopting xq in a project with an existing ledger](.claude/skills/executor-queue/references/adopting.md)
- [Examples: briefs, jobs, config and Stop hooks](.claude/skills/executor-queue/assets/)
- [Changelog](CHANGELOG.md)

## Contributing and tests

Everything the skill needs lives in [`.claude/skills/executor-queue/`](.claude/skills/executor-queue/): `SKILL.md`, `scripts/` (`xq.py` and its `executor_queue/` package), `references/` and `assets/`.
`.agents/skills/executor-queue` is a symlink to it for Codex. Keep the helper compatible with Python 3.8 and the
standard library. See [CONTRIBUTING](CONTRIBUTING.md). Run the offline test suite from this repository, with `pytest` and Git
available:

```sh
python3 -m pytest -q tests
git diff --check
```

The code layout (CORE, PORT, ADAPTERS, CLI) and how to add a new executor connector are described in
[CONTRIBUTING](CONTRIBUTING.md#code-layout).

See the [changelog](CHANGELOG.md) for version changes. The project is
released under the [MIT license](LICENSE). Use the [security policy](SECURITY.md) to report a vulnerability.
