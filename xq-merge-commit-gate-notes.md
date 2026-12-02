# Merge commit gate

Implemented `xq.py gate-commit [--allow "<reason>"]` in the CLI command layer and registered it in the parser.
No network operations, project hook installation, or commits were made in this worktree. Git commits and
hook installation in the tests are confined to temporary fixture repositories.

The gate checks the current checkout's `MERGE_HEAD` before resolving the queue root or configuration.
Ordinary commits return 0 silently and create no ledger state. Merge checks replay the shared, configured
ledger so a later `fixes`/`reject` verdict supersedes an earlier pass. An exact passed verified head is
accepted immediately; an ancestor of a passed verified head is accepted only with the same tree.
Incoming tails beyond a passed head are checked through the adapter's existing `split_status_commits`;
cloud status files for known cloud tasks are exempt, while additional implementation commits are refused.

Refusals return 1 and print the incoming short SHA, task IDs/verdicts with an exact recorded delivery or
verified-head match (or `no matching task`), and a verification command with the full incoming SHA.
`--allow` requires a nonblank reason during a merge and appends an `override` event with `id=gate-commit`,
`command=gate-commit`, `head`, `reason`, and timestamp. Overrides remain visible in `events` and do not
approve a task or authorize a later gate invocation. Outside a merge, the command stays silent and
does not record an override.

Git object names are enumerated in one batch to discard stale ledger heads before a single history query.
Trees and ancestry are compared in memory. There are no Git processes per task; status-tail classification
uses the existing adapter and checks each unique extra commit once per adapter. The 5,000-line stale-head
regression uses at most six Git calls; an end-to-end CLI benchmark including Python startup took **0.292 s**
and correctly returned 1. Runtime also depends on repository object/history size and cloud tail length.

Added the temporary Git repository tests first: the initial run had 21 expected failures because the
subcommand was absent. Coverage now also includes rejection/revoked passes, identical trees on unrelated
branches, different-tree descendants, invalid overrides, linked worktrees, a configured ledger, an actual
pre-commit refusal preserving HEAD and MERGE_HEAD, and cloud tails containing unreviewed changes.

Validation:

- `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_xq_gate_commit.py tests/test_architecture.py -q`:
  31 passed (before the final adapter-dispatch cleanup).
- Final run: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_xq_gate_commit.py
  tests/test_architecture.py tests/test_skill_layout.py::test_skill_frontmatter_size_and_version -q`:
  **32 passed in 20.91 s**, including the final adapter-dispatch cleanup.
- `git diff --check`: passed.

The login shell's `/usr/local/bin/python3` has no pytest. Tests use the existing Python environment on the
inherited PATH via a non-login Bash shell; no dependencies were installed. `SKILL.md` documents the project
pre-commit call and remains within the existing 125-line limit by joining existing paragraph continuations.
`CHANGELOG.md` has an Unreleased entry. The lead retains the full-suite run and project hook wiring.
