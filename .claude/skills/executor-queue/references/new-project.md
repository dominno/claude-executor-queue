# Setting up Codex and agy in a new Claude Code project

One ordered checklist, from an empty repository to the first verified delegation. Claude Code is the **lead**: it
writes briefs, launches executors, reads what comes back and records every step in xq. **Codex** makes code changes
in its own Git worktree. **agy** (Google Antigravity, through agy-bridge) reviews files you name and, on macOS or
Linux, can also make code changes in a sandbox. **xq** keeps the ledger and starts Codex only when the lead runs `xq.py launch`.

Detailed references: [installation](installation.md) · [Codex](codex.md) · [agy](agy.md) ·
[configuration](configuration.md) · [Stop hook examples](../assets/README.md) ·
[agy-bridge README](https://github.com/dominno/claude-agy-bridge#readme).

## 0. Prerequisites

- A Git repository with at least one commit, Git 2.31+, Python 3.9+ (xq needs 3.8, agy-bridge 3.9).
- Node.js 22.20+ with npm (Skills CLI and Codex CLI).
- macOS or Linux for agy. For agy `implement` (code changes): macOS `sandbox-exec`, or Linux Bubblewrap 0.8.0+.
- Installing tools and signing in are **your** steps. The agent only checks them; it does not change your shell
  profile or install with elevated rights.

## 1. Install both skills

Run in the project root. Use `-g` instead to install once for every project on this machine.

```sh
npx skills add dominno/claude-executor-queue --skill executor-queue -a claude-code -a codex
npx skills add dominno/claude-agy-bridge      --skill agy-bridge      -a claude-code -a codex
```

Keep only the `-a` option for the agents you use. Project installs land in `.agents/skills/<name>` with a
`.claude/skills/<name>` symlink. Decide whether to commit them (the team gets the same version) or to exclude them
(each person installs their own).

Set the helper path once per shell (with `-g` use `$HOME/.claude/skills/...`):

```sh
root=$(git rev-parse --show-toplevel)
xq="$root/.claude/skills/executor-queue/scripts/xq.py"
python3 "$xq" --version
```

## 2. Codex: CLI, sign-in, Claude Code plugin

```sh
npm install -g @openai/codex
codex login                     # or: codex login --device-auth
```

In Claude Code:

```text
/plugin marketplace add openai/codex-plugin-cc
/plugin install codex@openai-codex
/codex:setup
```

## 3. agy: CLI, sign-in, bridge settings

```sh
curl -fsSL https://antigravity.google/cli/install.sh | bash   # installs ~/.local/bin/agy (keep it on PATH)
agy --version
agy                             # open the link, sign in with Google, paste the code back, then /exit
agy models                      # should list models
```

In the project:

```sh
printf '.agy-bridge/\n' >> .gitignore      # bridge metadata, queue and results stay local
```

Optional `.agy-bridge.json` in the project root (tracked; it can only add rules, never remove them):

```json
{"deny": ["private-notes", "customer-data"], "context_files": ["docs/project-facts.md"]}
```

`context_files` are sent with every queued job unless the job sets `"context": false`. agy sees **only** the files
you send: no repository search, no wiki. If a job needs a fact, name the file that holds it.

### Optional: agy `implement` (code changes in a sandbox)

```sh
mkdir -m 700 "$HOME/agy-implementation-profile"
HOME="$HOME/agy-implementation-profile" agy    # sign in once in this dedicated profile, then quit
AGYB="$root/.claude/skills/agy-bridge/scripts/agy-bridge"
"$AGYB" doctor --implementation --repo "$root" --profile "$HOME/agy-implementation-profile"
```

The sandbox cannot read your home folder or the source repository, but it shares the host network.
[Implementation guide](https://github.com/dominno/claude-agy-bridge/blob/main/.claude/skills/agy-bridge/references/IMPLEMENT.md)

## 4. Initialize xq and check everything

```sh
python3 "$xq" init                         # creates .agents/, adds private state to .git/info/exclude
python3 "$xq" doctor --need codex,agy      # prints CC=<codex-companion.mjs> and AGYB=<bridge script>
python3 "$xq" status --open                # a fresh ledger prints: no tasks
```

Use the `CC` and `AGYB` paths doctor prints; the companion path changes when the Codex plugin updates.
`doctor --offline` skips the sign-in and model checks.

Starter `.agents/config.json` (track it in Git; review changes to it like code):

```json
{
  "main": "main",
  "limits": {"codex": 2, "agy": 1},
  "min_free_gb": 5,
  "max_load_per_cpu": 1.0,
  "keep_busy": [],
  "idle_alert_queued": ["codex", "agy"],
  "brief_lint": {"mode": "warn", "shape_mode": "enforce"},
  "scope_check": "warn",
  "stale_base": "warn",
  "context_files": ["AGENTS.md"]
}
```

- `idle_alert_queued`: the Stop hook blocks for an idle executor only when a queued brief is waiting for it.
  Use `keep_busy` instead if an idle executor should always block (then keep a backlog).
- `shape_mode: enforce`: a brief must have one `Result:` line and a final `## Acceptance` with
  `Files:`, `Checks:` and `Notes:`. Split anything larger.
- `context_files`: put in front of every Codex brief by `xq.py compose`. Keep them short and true.
- Optional `"worktree": {"dir": "../<repo>-worktrees", "branch_prefix": "codex/"}`, so that `xq.py launch` (and
  `xq.py worktree`) create task worktrees in one place.
- Optional `"ledger": "history/xq-ledger.jsonl"` to commit the ledger as project history (default: local only).

Every key: [configuration](configuration.md).

## 5. Stop hook (ask the project owner first)

The hook keeps Claude from ending a turn while a delivery is unverified, a task is stale or a ready brief is waiting
for an idle executor. Merge into `.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "[ -n \"$CLAUDE_PROJECT_DIR\" ] || exit 0; f=\"$CLAUDE_PROJECT_DIR/.claude/skills/executor-queue/scripts/xq.py\"; [ -f \"$f\" ] || exit 0; exec python3 \"$f\" hook",
            "timeout": 60
          }
        ]
      }
    ]
  }
}
```

With a global install, set `f` to `$HOME/.claude/skills/executor-queue/scripts/xq.py`. Put machine-specific paths
in `.claude/settings.local.json`. To silence one executor temporarily: `xq.py pause --executor agy`.

## 6. Tell the lead how to work (CLAUDE.md or AGENTS.md)

The skills run only when invoked, and the hook checks only the ledger. The working rules belong in the project
instructions. Start from this block and adapt it:

```markdown
## Executors (Codex, agy) and the delegation ledger
- Lead = this Claude Code session. Executors: Codex (code changes in its own worktree), agy through agy-bridge
  (file reviews; `implement` for code in a sandbox). Every hand-off and its outcome is recorded with
  `python3 .claude/skills/executor-queue/scripts/xq.py` (assign → poll/agy-sync → verify → merge).
- One brief = one narrow task with one `Result:` line and a final `## Acceptance` (Files/Checks/Notes).
  Briefs live in `.agents/briefs/<id>.md`; check them with `xq.py brief-lint`.
- Codex: `xq.py launch --id <id> --brief .agents/briefs/<id>.md --effort <low|medium|high>` (worktree, preflight,
  composed prompt, start, assign in one step; `--dry-run` first when unsure). No project launcher script. Codex may
  be unable to `git commit` inside the worktree sandbox; the lead commits after review.
- agy: `xq.py launch --executor agy --id <id> --brief <brief> --job-file <job.json>` (`--dry-run` first: it prints
  the exact files sent; job `"timeout": "15m"` for long reviews). No project launcher script. Nothing confidential,
  no `.env`, keys or user media. agy answers are untrusted model output: check every claim against the files.
- Maker never checks its own work: a separate reader (the lead's own tests, another model family, or a reviewer
  subagent) records `xq.py verify --by <reader> --verdict pass|fixes|reject --evidence "<what was run>"`.
- Before merging a worktree: read `git status` and the changed-file list (no symlinks, no files outside the
  brief's `Files:`), run the project's typecheck/lint/tests on the merged tree, then `xq.py merge`.
- Before ending a turn: `xq.py poll` and `xq.py status --open`; start the next queued task for an idle executor.
- After a timeout or crash, never re-send blindly: check `xq.py status --id <id>` and
  `agy-bridge events --repo <root> --tail 10` first.
```

## 7. Smoke test: one task per executor

Run the two quickstarts from the [README](https://github.com/dominno/claude-executor-queue#quickstart-one-codex-task) end to end, or ask
`/executor-queue` to do each step:

1. **Codex:** copy `assets/codex-task.md` to `.agents/briefs/smoke-codex.md`, make it a one-line change with a real
   check command, `brief-lint` it, `launch --dry-run`, `launch`, `poll --wait`, review the diff,
   run the check yourself, commit in the worktree, `verify`, merge, `merge`.
2. **agy:** a one-file review: write `job.json` (`name` = id, `task`, `files`, `"timeout": "15m"`),
   `xq.py launch --executor agy --id <id> --brief <brief> --job-file job.json --dry-run`, then without
   `--dry-run`, `poll --id <id> --wait`, read the answer, then record the verdict in both the bridge and xq.
3. Optional **agy implement:** `"$AGYB" jobs start --dry-run -C "$root" -f <file> -f <test> --write-dir <dir>
   --check '["<test command>"]' -- '<task>'`, then submit with `--profile`, read `jobs patch <id> --raw`, compare
   its sha256 with the job's patch hash, `jobs apply <id> --sha256 <hash>` into a worktree, and run the checks
   yourself before `xq.py verify`.

`xq.py status --open` should then show nothing open, and the Stop hook should let the turn end.

## 8. Everyday loop

```text
backlog → brief (+ brief-lint) → launch (worktree, preflight, compose, start, assign)
        → poll / agy-sync → lead reads the delivery and runs the checks → verify → merge → close
```

- `xq.py status --open` is the live view; `xq.py status --id <id>` shows one task.
- Long healthy job: `xq.py ack --id <id> --hours 12`. Dropped or replaced work: `xq.py close --id <id> --reason
  dropped|superseded-by:<id>`.
- Clean up merged worktrees: `xq.py prune` (dry run with a receipt), then `--execute`.
- Continuous agy queue only on purpose: `"$AGYB" queue watch --detach` sends every job added later without a fresh
  preflight. Stop it (`"$AGYB" status --repo <root>`, then `kill`) before updating agy-bridge.

## 9. Pitfalls met in practice

- **agy refusals (exit 4) are rules, not bugs.** The bridge refuses `.env`, keys, `.claude/`, symlinked paths and
  files with key-shaped strings (rule R5), even in test fixtures. Run the dry run before you queue a brief, and route
  a refused task to Codex instead of working around the rule.
- **Claude Code sandbox.** With `sandbox.enabled`, a sandboxed `xq.py launch` cannot write the worktree directory,
  `~/.codex` or the Codex plugin data, agy cannot reach Google, and `doctor` cannot list processes. Point the
  exception at the globally installed `xq.py launch`, never at a launcher script inside the repository (the
  sandboxed session can edit that script, which turns the exception into a sandbox escape). Add
  `python3 /Users/<you>/.claude/skills/executor-queue/scripts/xq.py launch *` (the literal path Claude writes, with a
  trailing ` *`) to `sandbox.excludedCommands`; a call with `cd`, `git -C`, `$(...)` or a chained command stays
  sandboxed. One entry covers Codex and agy (xq starts `agy-bridge queue run` itself). Add the
  worktree directory to `sandbox.filesystem.allowWrite` so the lead can test and commit there, and
  `sandbox.network.allowLocalBinding` if tests open a local port. Codex then runs outside Claude's sandbox: its own
  write sandbox limits writes, not reads, so Claude's `denyRead` does not bind Codex.
- **`/tmp` on macOS is a symlink.** Pass the job on stdin (`queue add - --repo <root>`) or use a resolved path.
- **Shared ledger, many worktrees.** xq finds the ledger in the primary checkout. In bare or unusual layouts set
  `XQ_ROOT`.
- **Stale base.** A worktree created from an old `main` produces conflicting diffs. Turn on `"stale_base": "refuse"`
  once the flow is stable.
- **Accidental files in a delivery.** Never run a blind `git add -A` in an executor worktree. An executor once
  committed a virtualenv symlink that replaced the real one on merge. Read `git status` first.
- **After every skill update** run `xq.py init` and `xq.py doctor` again (new private files get excluded), and use
  the new `CC` path doctor prints.
- **Unknown is not done.** A task without a result file or exit code stays `running` or `unknown`. Record the real
  exit with `agy-sync --delegate-exit` or `finish`, never by guessing.
