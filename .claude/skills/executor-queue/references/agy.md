# agy review recipes

## Setup

agy is Google Antigravity's CLI; xq talks to it only through [agy-bridge](https://github.com/dominno/claude-agy-bridge),
which checks every file before it is sent. Installation and sign-in are user actions.

1. Install the agy CLI (macOS or Linux): `curl -fsSL https://antigravity.google/cli/install.sh | bash`
   (binary in `~/.local/bin/agy`, keep that folder on `PATH`), then `agy --version`.
2. Sign in once: run `agy`, open the printed link, sign in with your Google account, paste the code back, then `/exit`.
   `agy models` should list models. agy-bridge exit 11 later means a missing login.
3. Install agy-bridge (Python 3.9+): `npx skills add dominno/claude-agy-bridge --skill agy-bridge -a claude-code -a codex`
   (add `-g` for every project, or pass a local clone path), or the Claude Code plugin:
   `/plugin marketplace add dominno/claude-agy-bridge` and `/plugin install agy@agy-bridge`.
4. Run `xq.py init`, then `xq.py doctor --need agy`. It prints `AGYB=<path to the bridge script>`; use that path
   in every command below. `--offline` skips the bridge's model-access check, so sign-in stays unverified.

Doctor first looks for agy-bridge installed as a skill, in this order: `.claude/skills/agy-bridge/scripts/agy-bridge`
and `.agents/skills/agy-bridge/scripts/agy-bridge` in the project, then the same two paths under `~`, and prints the
location it used. Otherwise it reads `installed_plugins.json` (`agy@agy-bridge`, then the legacy
`agy@agy-bridge-local`). It runs the installed bridge's own `doctor` to check CLI compatibility and sign-in. Queue
integration requires **both** `queue --help` and `verdict --help` to succeed, which distinguishes builds that share a
version number; if either fails, update agy-bridge (`npx skills update` or `/plugin update agy@agy-bridge`) and rerun
doctor.

## Single review

Use `xq.py poll --id <id>` to refresh one registered review from local artifacts. [Status and refresh commands](job-status.md)
`doctor --need agy` runs the installed bridge's diagnostics, including its network check for model access.
Use `xq.py doctor --need agy --offline` for local checks. A successful offline check confirms local setup
while sign-in and model access remain unverified.
`xq.py` means the installed helper; `$root` is the absolute primary checkout,
`$wt` its review worktree and `$rb` the recorded review base SHA
(`rb=$(xq.py status --id <id> --field review_base)`, which falls back to `base`; never the moving branch).


Use the resolved `"$AGYB"` in every CLI invocation. Start with `"$AGYB" dry-run --repo <root> --file <path> -- '<task>'` (`/agy-bridge dry-run` in Claude Code) and read the manifest for **each new file set**.
Immediately before each delegate or queue run, run `xq.py preflight --executor agy` and proceed only on exit 0.
Run preflight before recording a running assignment, so the new task does not consume its own last slot.
For a single review, record `xq.py assign --id <id> --executor agy --brief .agents/briefs/<id>.md`
after preflight and before running `delegate`. Use a fresh ID. Capture the delegate's exit code immediately, even when it fails:
run delegate and the sync in ONE Bash call with timeout 600000 ms, and give delegate `--timeout 8m` so it ends first.
```sh
xq.py preflight --executor agy || exit $?
# Record the running assignment here, after preflight and before delegate.
"${AGYB:?}" delegate --repo "${root:?}" --timeout 8m --file A --out "${root:?}/.agy-bridge/delegate/<id>.md" --cite --require-verified -- '<task>'; rc=$?
python3 "${CLAUDE_SKILL_DIR}/scripts/xq.py" agy-sync --delegate-exit "<id>=$rc" --out "${root:?}/.agy-bridge/delegate/<id>.md"
```
If the tool killed the call, check `"${AGYB:?}" events --repo "${root:?}" --tail 10` before retrying. Until the exit is
recorded, `poll`/`agy-sync` on the running task print the `--delegate-exit` hint when `.agy-bridge/delegate/<id>.md` exists.
Use an absolute `--out` for both commands, and make this `--delegate-exit` sync the first sync after a delegate.
Plain delegate output goes to `.agy-bridge/delegate/`, a folder ordinary `agy-sync` never scans: a plain answer is
model text, and a line such as `exit_code: 0` inside it must never be read as bridge metadata: the exit comes only from
`--delegate-exit`. An answer may quote the bridge's v2 marker (a review of bridge code); `--delegate-exit` refuses only a file
that starts with the exact bridge result prefix, or a task with a queue archive. A failed delegate can leave no result or archive;
a plain successful answer may lack bridge metadata. Ordinary sync cannot infer either outcome.
The explicit exit records done for 0 (requires a result file), failed otherwise (file may be absent),
without verification. Inspect the actual answer/failure, then independently verify or request a fresh review.
Delegate `--cite` annotates citations. `--require-verified` (in the recipe, matching the queue's strictness) makes unverified citations return exit 17.
The bridge stages the approved manifest. Run agy in a trusted environment because
staging does not isolate the process from the host. Exclude confidential data,
`.env`, credentials, `.claude/` and user media from the task and its inputs.

The bridge refuses worktree roots and out-of-repo inputs. For worktree review, export a diff inside the primary repo
from the recorded review base (never the moving branch), then append each wanted untracked file:
```sh
f="$root/.agents/review/<id>.diff"
mkdir -p "${f%/*}"
git -C "$wt" diff "$rb" > "$f"
git -C "$wt" ls-files -o --exclude-standard
git -C "$wt" diff --no-index /dev/null -- <untracked file> >> "$f" || true
```
List untracked files with `ls-files -o` and leave out caches and build output. Do not use `git add -N`: it leaves
intent-to-add entries in the worktree index (if you used it, run `git -C "$wt" reset -q`).
Before delegating with `--repo "$root"`, compare `git -C "$wt" status --porcelain` with every path in the diff and
check `git -C "$wt" ls-files -v | grep -v '^H'`: skip-worktree and assume-unchanged edits are invisible to status.
Inspect the diff locally, including newly created files. Binary files need explicitly named review inputs;
ignored files are omitted and need separate inspection if in scope.
Review exports are local and git-excluded automatically.

## Queued reviews

Queue job schema (name must equal xq id and be unique across pending/archive/results):
```json
{"name":"review-01","task":"Check these sources","files":["src/parser.py","tests/parser.py"],"model":"gemini-3.8-flash-low","timeout":"5m","cite":true,"context":false,"need":false}
```
`name`, `task`, `files` are required; other fields are optional. Omit model to use agy's default.
`files` takes explicit repo-relative regular paths. Globs, traversal and symlink components are refused.
Set `context: false` for the exact manifest above. By default, a job also sends the bridge's configured
`context_files`. Leave `need: false` unless the user has specifically authorized additional files requested
by the model. Queue runs annotate citations for every job. With `cite: true`, unverified citations mean
exit 17. Unknown fields or invalid jobs yield exit 1, while rule, path or lock refusals yield exit 4.
`"remote": true` (optional `"remote_project"`) runs the job on an agy remote agent in Google's cloud: the
files are pasted into the prompt and the conversation stays in that remote project. Use it only when the user
explicitly asks for a remote agent; the account's running-environment limit yields exit 10. xq records the job
the same way.

**One step:** `python3 "$xq" launch --executor agy --id <id> --brief .agents/briefs/<id>.md --job-file job.json`
validates the job with `queue add --dry-run` (printing the files it sends) before anything is recorded, refuses
when other jobs are pending (they would be sent too; `--no-run` adds and promotes without running), records the
queued assign, adds the job, runs preflight (a refusal leaves the task queued; a rerun finds the job pending and does
not add it twice), promotes the assignment and starts `"$AGYB" queue run --repo "$root"` detached, with its output
in `.agy-bridge/queue/launch-<id>.log`, so no tool timeout can interrupt it. With an active watcher it runs
preflight and promotes first, then adds, and starts no run. `--dry-run` changes nothing. Then
`python3 "$xq" poll --id <id> --wait`. The job's `timeout` defaults to `5m` (exit 12 when exceeded); set
`"timeout": "15m"` or more for long reviews. Codex-only options (`--effort`, `--model`, `--worktree`) are refused:
an agy model goes in the job file.

Manual steps (custom launchers):

1. Use `assign --queued` and `"$AGYB" queue add job.json --repo "$root"` to stage each job. Use the bridge's
   default queue and result directories so xq can reconcile the artifacts.
2. Inspect the entire pending set in `.agy-bridge/queue/`. Confirm that every `.job` matches a current xq
   assignment, an inspected manifest and the user's authorization. Coordinate with other producers to keep
   the set stable through launch. If an unrelated job is pending, use `delegate` for an independent review.
3. Run preflight, check that the batch fits the available xq capacity, promote every matching assignment and
   then run `"$AGYB" queue run --repo "$root"`. The bridge processes all pending jobs in filename order.
   xq assignment status has no effect on job selection.

The bounded xq flow uses `queue run`. A `queue watch` waits for newly added jobs and can start them without a
fresh xq preflight. Start a watcher only when the user has explicitly requested continuous processing and
every job admitted to that queue will be explicitly authorized.

Read the result header first: nonempty FILES NOT SENT or exit 15/16/17 means reject or a newly authorized rerun.
VERIFIED means only that a citation exists in an input, not that the conclusion is true. `xq.py agy-sync` reads
`.agy-bridge/results/` and `queue/done|failed`. A result counts as bridge output only when it is a complete
agy-bridge v2 queue result: it starts with `# <task id>`, the warning line and `<!-- agy-bridge-result-v2 -->`, its
header holds a top-level `exit_code:` line and at least one `### Attempt N (round N)` block before `## Round 1`, and
it ends with a `<!-- agy-bridge-result-sha256: <hex> -->` line matching the rest of the file (at most 8 MiB). A file
that carries the v2 marker but fails these checks is reported as PROBLEM. Any other file, including one with a
model-written `exit_code:` line or `## Answer` heading and legacy results without the v2 marker, is plain delegate output: sync observes
`unknown` with the hint `plain delegate output; record its exit with xq.py agy-sync --delegate-exit <id>=<code> --out <abs path>`
and never records a finish from it. Missing or unrecognized headers need explicit `--delegate-exit` with absolute
`--out`, or manual finish/reconciliation.
The bridge's failed archive can establish failure even for a refusal result without an exit header.
If a review was closed while running, sync can record its terminal result while preserving the closure.
Record actual review both in xq and `"${AGYB:?}" verdict --repo "${root:?}" --job <id> --verdict <v> --by <reader> --evidence '<checks>'`.
For a delegate review always pass `--results-dir .agy-bridge/delegate` to the bridge verdict (it works with every
bridge version).

To drop a queued job that has not run, cancel it in the bridge first, then retire the ledger entry:
`"${AGYB:?}" queue cancel <id> --repo "${root:?}" --reason dropped`, then `xq.py poll --id <id>`, then
`xq.py close --id <id> --reason dropped`. A failed archive whose result is a bridge refusal
(`<!-- agy-bridge-refusal-v1 sent: no -->`, or a legacy `# Queue refusal` result) is recorded as `failed` with
`not_sent: true` and the path under `refusal` (not `result`), so `close --reason dropped|superseded-by:X` needs no
verdict; `close` on a still-running task imports such a refusal itself. `sent: maybe` refusals keep `result` and need
a verdict. A failed plain delegate whose `--out` file does not exist records no `result` either.
`close` refuses while a regular `.agy-bridge/queue/<id>.job` is pending (the next queue run would still send it) and
prints the cancel command (or, when `queue cancel --help` fails, the manual removal plus `close --force`);
`close --force` closes anyway with a WARN.
With an active runner or watcher, `queue add` sends the job immediately: `assign --queued` and `preflight --executor
agy` print a NOTE; run preflight and promote before `queue add`. When the watcher already ran a queued task (only its
own `queue/done|failed/<id>.job` and `results/<id>.md` exist), promotion imports the result in place
(`ran_before_promote: true`) with a WARN that preflight was bypassed, instead of demanding a fresh id.
`doctor --need agy` also probes `queue cancel --help` and `queue watch --help` (`--detach`), naming the recipe step a
missing feature breaks.
Ignore `.agy-bridge/` and scan for accidentally tracked results before every push.


## Implementation jobs

agy-bridge `implement` edits an isolated snapshot of the files you send and saves a patch you review; nothing reaches
your checkout until you apply it. `launch --implement` starts such a job from an ordinary brief and records it:

```sh
xq.py launch --executor agy --implement --id add-parser-test --brief .agents/briefs/add-parser-test.md --dry-run
xq.py launch --executor agy --implement --id add-parser-test --brief .agents/briefs/add-parser-test.md \
  [--worktree "$wt"] [--model <name>]
xq.py poll --id add-parser-test --wait
```

The brief is the job's task text (at most 20,000 characters, the bridge's limit). Its final `## Acceptance` `Files:`
line (the field `brief-lint` already checks) becomes the inputs and the write scope:

| `Files:` item | Sent as | Write scope |
| --- | --- | --- |
| an existing file, `src/parser.py` | `--file src/parser.py` | only sent files may change, unless another item adds a write dir |
| a glob, `src/**/*.py` | `--glob src/**/*.py` | `--write-dir src` (the folders before the first wildcard) |
| an existing directory, `src/lib` | `--glob src/lib/**` | `--write-dir src/lib` |
| a path that does not exist yet, `tests/test_parser.py` | nothing | `--write-dir tests` |

Once any write dir exists, the sent files' folders become write dirs too (otherwise they could not change); nested
folders collapse to the outer one. A glob without a folder (`*.py`), an absolute path or `..` is refused; a new
root-level file widens the scope to `.` with a WARN. `Files: none` is refused: an implementation needs a scope.

Launch order: the bridge's `implement --dry-run` (prints the manifest and refuses what the bridge refuses), preflight
(load, disk, slots and the model check below), `implement` (prints the job id), then the assign event with
`job: <id>` and `implement: true`. A refusal at any step starts and records nothing. An unreadable start answer is
reported as an uncertain launch: list `"$AGYB" jobs list -C <folder>` before retrying. `--worktree` is the folder the
job snapshots (default: the primary checkout) and is recorded on the task. Config `agy.model` and `agy.profile` are
passed as `--model` and `--profile`; `--model` overrides `agy.model`. `--job-file`, `--no-run`, `--context`, `--out`,
`--effort`, `--base` and `--full` do not apply.

`poll` (`--id`, `--executor agy` or plain) reads `"$AGYB" jobs show <job>` and records the finish itself:

| `jobs show` phase | xq |
| --- | --- |
| `prepared`, `queued`, `running`, `checking`, `cancel_requested` | stays running (observation `running`) |
| `ready`, `verified`, `applying`, `applied` | `finish --status done`, with `agy_phase`, `patch_sha256` and `check_exit` |
| `checks_failed`, `no_changes`, `timed_out`, `failed`, `quota`, `auth_required`, `canceled` | `finish --status failed`, with the bridge's detail (redacted, 2,000 characters) |
| `interrupted` | stays running (observation `unknown`): resume with `jobs resume <job>`, or cancel and close |

A `done` finish is a patch to review, not a verified change: read `"$AGYB" jobs patch <job> --raw`, compare its
sha256 with the recorded `patch_sha256`, apply it with `"$AGYB" jobs apply <job> --sha256 <hash>` in a worktree, run
the brief's `Checks:` yourself, commit, then `xq.py verify --id <id> --head <commit>`. A summary that says `WARN check
inputs changed by the agent` means the bridge's own check is not trustworthy until those files are reviewed.

### Model preflight

agy removes models between versions, and a job naming a removed model fails at once. `preflight --executor agy`
checks the model a job will use: `--model`, a queue job file's `model`, or config `agy.model`. It runs `agy models`
(the agy CLI, in an empty temporary folder; agy-bridge has no listing of its own) and refuses a name that is not
listed. If `agy models` cannot run, it uses config `agy.models` as an allow-list; with neither, a configured model is
refused. Without any configured model nothing is checked (agy's default model). `launch` runs this check before a
queue job is added and before an implementation job starts. Example config:

```json
{"agy": {"model": "example-model-high", "models": ["example-model-high", "example-model-low"],
         "profile": "/absolute/path/to/agy-profile"}}
```
