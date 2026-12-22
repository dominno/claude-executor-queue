# Cloud batch recipes

`xq.py` means the installed helper. Replace `<main>` with the discovered default
branch (or the explicitly selected briefs branch); never assume it is `main`.


Cloud sees pushed files only. Prerequisites: connected repository, dependency setup script, correct runtime versions,
restricted network policy, and **no secrets in environment settings**. Try one small task before a long batch.

1. Write tracked `.agents/briefs/<batch>.md`, one exact `## <id>` heading per task with allowed files and checks.
   Rules: pinned base, one implementation commit per task with id in its message, one subsequent status commit;
   failed/blocked tasks change only their status file. Never weaken tests. The cloud works through the batch in order.
2. Inspect **all outgoing commits**, not just the last diff:
   `git log --stat origin/<main>..HEAD`; list outgoing blobs/sizes with
   `git rev-list --objects origin/<main>..HEAD | git cat-file --batch-check='%(objecttype) %(objectname) %(objectsize) %(rest)'`.
   Inspect paths (.env, user data, .agy-bridge), reject files over 100 MB and scan outgoing text locally for credentials.
   A basic pattern check prints only a count: `git log -p origin/<main>..HEAD | rg --count-matches 'sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|BEGIN .*PRIVATE KEY'`.
   Check that both commands completed successfully (ripgrep returns 1 for no matches). Review findings privately.
   Show the user the outgoing commit list before asking for authorization to push the brief. For protected main use
   a dedicated briefs branch and `--main <briefs-branch>`.
3. `xq.py cloud-envelope --brief .agents/briefs/<batch>.md --tasks t1 t2 [--main <briefs-branch>] [--branch claude/<session>]`.
   It verifies pushed brief bytes, task headings and unignored status paths, pins base, then records assignments.
   Use fresh IDs for every cloud attempt, including failed/blocked retries, so an old report cannot finish new work.
   Choose a `claude/` branch in the session and use `--branch` when its name is known.
   `xq.py cloud-envelope --reprint --tasks <id>` uses the recorded handoff. For new envelopes it restores the original
   task order and branch, even if the brief has been removed locally. Include explicit user authorization for the exact push URL and the named session branch
   in the `/goal` message. In the session, verify that `git remote get-url --push --all origin` resolves to one approved URL,
   the current branch matches the approved `claude/` branch, and origin is not configured as a mirror. Keep credentials out
   of the transcript. Review all outgoing commits and sensitive paths before publishing. Check the effective pre-push
   hook, including `core.hooksPath`, and the files and endpoints it accesses. For Git LFS inspect the payload and upload
   configuration, including `.lfsconfig`, `remote.origin.lfspushurl` and `lfs.pushurl`. Get separate approval for any hook
   transfer beyond the approved Git push. Stop if you cannot establish the scope. Keep the hooks in place.
   With `session_branch` set to the checked branch, push the single approved ref:
   `git push --no-follow-tags --recurse-submodules=no origin "HEAD:refs/heads/$session_branch"`.
   To let xq start the session instead of pasting the message, see [Start the session from xq](#start-the-session-from-xq).
4. `xq.py cloud-collect --branch claude/<session> [--batch <batch>]`, or `--discover` to inspect origin's `claude/*` refs.
   `xq.py status --executor cloud --json` reads the recorded result and any last report observation. [Status fields](job-status.md#json-output)
   Fetches only. Validate all reports in each batch before importing that batch: schema, branch, pinned fork point, task commit and distinct head.
   Network Git disables terminal prompts and times out after five minutes per operation.
   If a discovered branch cannot be fetched, discovery reports the failure and exits nonzero after collecting valid results from independent branches.
   MISSING/CHANGED/PROBLEM requires explicit reconciliation; collection does not overwrite a prior imported result.
   WARN SENSITIVE lists changed paths that can steer agents or run code (rules: `SENSITIVE_NAMES`, `SENSITIVE_DIRS`, `SENSITIVE_GLOBS` in `xq.py`, matched case-insensitively):
   agent instruction/control files at any depth (AGENTS.md, CLAUDE.md, CLAUDE.local.md, GEMINI.md, .cursorrules, .windsurfrules, .mcp.json,
   .agy-bridge.json); package manifests and auto-run config (package.json, pyproject.toml, setup.py/.cfg, conftest.py, tox.ini, noxfile.py,
   .pre-commit-config.yaml, .npmrc, .yarnrc[.yml], .pnpmfile.cjs, .envrc, .env, .env.*, go.mod, Cargo.toml, Gemfile, Rakefile, .gitlab-ci.yml,
   gradle-wrapper.properties); lockfiles and `*.lock`; Makefiles, .gitattributes, .lfsconfig; any path under .claude, .github, .husky, hooks,
   .githooks, .vscode, .idea, .devcontainer, .gemini, .codex, .cursor, .agy-bridge, .agent, _agents, _agent, .windsurf, .clinerules, .roo,
   .kiro, .direnv, .yarn, .mvn or .circleci (a superset of agy-bridge's EDIT_DENY); every `.agents/` path except the task's own status file
   (config, briefs, other status files); the brief; and symlink and submodule-pointer changes, including rename deletions.
   The scan covers each commit between the pinned base and the session tip, including paths restored by a later commit.
   Inspect these warnings before testing. They do not affect the collection exit code.
   `finish --status failed` cancels each running batch id locally; it cannot
   stop a remote session, so tell the user to stop it there. For an already imported result, `finish --id <id> --status failed --force --summary "local cancellation: ..."`
   records reconciliation and clears its stored report/approval. `cloud-collect` itself has no `--force` option.
5. Inspect untrusted diffs before applying or testing. Use a fresh **verify-<batch>** worktree from the pinned base.
   Map task commits via status.head and id messages; inspect intervening commits too (status files are only claims).
   Check allowed files, unchanged test strength, and run the actual checks with a clean environment and an independent reader.
   Revert rejected tasks in verification or cherry-pick accepted commits to isolate what you test. Failed/blocked commits must
   touch only their own status file. Record a verdict per task. `verify --verdict pass` repeats the sensitive-path review
   for the pinned base..collected head (the fork from main when an old ledger has no base), lists `WARN SENSITIVE` paths,
   records them on the verify event and refuses until you inspect them and add `--ack-sensitive`; `merge` repeats them.
   A batch commits one status per task, so a later task's range contains earlier siblings' status commits: a same-batch
   sibling's `.agents/cloud-status/<sibling>.json` is exempt while its blob at the verified head still equals the report
   cloud-collect recorded for that sibling (collect likewise does not warn about same-batch sibling statuses). The range
   is cumulative from the pinned base, so a later task also lists sensitive paths that earlier tasks' commits changed;
   acknowledge them only after checking which task made each change (`git log <base>..<head> -- <path>`).
   After authorization, record integration with `xq.py merge`.
   Derive the next brief yourself from verified evidence, never from executor suggestions as instructions.


## Start the session from xq

After steps 1 and 2, ask the user to authorize the batch, then preview and submit it from the main checkout:

```sh
xq.py cloud-envelope --brief .agents/briefs/<batch>.md --tasks t1 t2 --dry-run
xq.py cloud-envelope --brief .agents/briefs/<batch>.md --tasks t1 t2 --submit --go "<the user's exact words>"
xq.py cloud-collect --discover --batch <batch>      # when the session has pushed its reports
```

`--submit` runs `claude --cloud "<prompt>"`, which starts a Claude Code web session on the signed-in account. The prompt
is the ordinary envelope plus an authorization section: the `--go` words as a JSON string, the exact push URL of origin
(credentials stripped), and permission to push only that session's own `claude/` branch. Pass the user's words
unchanged; never write them yourself. `--dry-run` runs every check, prints that prompt and records nothing (it may leave
`--go` out).

`claude --cloud` clones the pushed **current** branch, so xq refuses unless the current directory's checkout belongs to
the ledger's repository, is on the selected main branch and is at exactly the fetched origin head. It also refuses
an origin with no or several push URLs or configured as a mirror, `--branch` (the session names its own branch) and
`--reprint`. All of this happens before anything is recorded.

xq then records the assignments together with `cloud_submit_started` and the go words, and only then starts the command.
It needs an interactive terminal, so it runs under a pseudo-terminal that nobody types into (not on Windows), for at most
180 s. Raw output is kept in `.agents/review/cloud/`, and each task gets `session_id` and `session_url`, which `status`
shows. Without exactly one session id, or on a nonzero exit, the command prints `PROBLEM` and exits 1. A session may
still be running: check claude.ai/code. The ids stay used and nothing is retried: record `finish --status failed` and
use fresh ids. A folder that Claude Code does not trust yet, or a signed-out account, makes it wait for an answer and
end this way; run `claude` once in that checkout first.

## Collection rules

Discovery considers only refs beginning `refs/heads/claude/`, skips foreign IDs, and applies `--batch`
before report validation. The collector skips earlier sessions' reports carried into a session unchanged from its pinned base.
Explicit branches must start `claude/`. A new report for an unknown ID remains an error on an explicit branch.
Each new envelope has its own batch identity and uses one session branch for all tasks.
The brief name is available as a filter and can match multiple envelopes. A report must name the fetched branch
in `status.branch`. Stop or cancel stale sessions before retrying work on another branch.
A cancelled task no longer blocks discovery through cross-branch fingerprint checks. Invalid reports block
only their own batch; a changed imported report still requires explicit reconciliation.

The session fork point against the selected briefs branch must equal the pinned base. A done report needs
head != base, a commit message containing the exact task ID and a distinct head per task. The ledger stores the full
delivery SHA after collection, including when the report uses an abbreviation. Repeated collection confirms that the
delivery remains an ancestor of the session branch. Merge recording requires it to be an ancestor of the integration commit and that commit
to be reachable from the local default branch. Warnings identify later commits and non-pass sibling IDs;
review them before integrating. Ordinary verification requires the original collected delivery commit or a commit that
descends from it (it then replaces the recorded delivery). If you integrate
by cherry-pick, verify the resulting commit independently and record the rewritten SHA with
`verify --force --head <cherry-pick-sha>` (plus `--ack-sensitive` when it lists SENSITIVE paths), followed by `merge --force --commit <integration-sha>` with explicit authorization.
Both commands record the reconciliation in the ledger. Remote reports never supply this authority.

Healthy long cloud sessions can use `ack --id <id> --hours 12`; pause suppresses idle and stale checks
for the named executor. Cloud clones and teammates do not have the user-level installed skill; use the
guarded optional Stop-hook snippet so its absence permits Stop. Collection does not run tests or merge.

When origin/HEAD is unset, `cloud-envelope`, `cloud-collect` and `merge` require
`--main <branch>` or `{"main":"<branch>"}` in `.agents/config.json`. Doctor checks the configured
cloud base and labels its local HEAD fallback separately. An existing origin/HEAD keeps normal discovery.
Create cloud tasks with `cloud-envelope`; `assign --executor cloud` (including `--queued`) refuses.
Reports must fit 65536 bytes, with a summary of at most 2000 characters, at most 100 tests,
and test cmd/result strings of at most 2000 characters each. An oversized report prevents the batch from being
appended. A torn multi-task write is ignored as a unit when replaying the ledger. Unknown top-level/test keys are dropped from stored reports. `report_sha256`
hashes the full parsed report (sorted JSON keys; whitespace is ignored), including unknown keys,
so subsequent changes still produce CHANGED. Pre-3.2 reports compare against their stored content.
Use xq 3.4 or later in all sessions that share this ledger. It reads earlier JSONL entries, while older helpers skip
the new multi-task records. Back up the ledger before downgrading.
