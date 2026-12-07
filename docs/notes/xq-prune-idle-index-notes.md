# xq-prune-idle-index delivery

## Base and scope

- Base: `94615809a3de26d80f5d8117dc38453de5e839e0` (3.9.0 prune merge). Local `main` resolves to the same commit.
- Checked `git log --oneline -5`, all local/remote branch names, relevant all-ref history and `rg` matches before editing. Prune already existed; this delivery changes only its activity calculation, regression tests and changelog.
- This skill worktree contains no AGENTS.md, CLAUDE.md, course wiki or local delegation ledger. Used the supplied standing context; did not open the main checkout or sync/copy files from it.
- Notes are under `courses/phase4/briefs/`, following the preamble's explicit location rule rather than placing the brief's basename at the repository root.
- No network, commits, merges, queue changes or real-worktree pruning. All prune execution in checks uses disposable test repositories; lsof/resource readings are stubbed.

## Changes

- `prune_activity` lists tracked and non-ignored untracked paths using hardened `git ls-files --cached --others --exclude-standard -z`, then reads their mtimes with `lstat`. Git metadata, ignored output and checkout/directory mtimes no longer count as work activity.
- Creation remains a separate guard: checkout birthtime (conservative checkout ctime fallback where unavailable) and Git registration directory birthtime where available. Registration-directory ctime is excluded because index replacement changes it. Keeping the registration birthtime preserves the existing macOS young-worktree/backdated-checkout test.
- Standard Git exclusions include `.gitignore` and `.git/info/exclude`; no new configuration or cleanup policy was introduced. Ancestry, both cleanliness scans, unique untracked-file protection, ledger, keep list, project command, process-cwd checks and receipts are unchanged.
- New regressions exercise actual clean `git status` index rewrites, recent index/HEAD/log/ref/gitfile/gitdir timestamps, recent tracked/non-ignored untracked files (including a newline in the name), and recent ignored files/directory timestamps. Every new scenario runs under normal and ledger-merged 1-hour pressure eligibility.
- Added an Unreleased changelog entry.

## Checks

- Requested command `python3 -m pytest -q tests/test_xq_prune.py`: could not start because default Python 3.12 has no pytest. No packages installed.
- Red run using installed pytest: `/usr/local/bin/python3.9 -m pytest -q tests/test_xq_prune.py` — **16 failed, 54 passed** before the implementation change; failures were the new metadata/ignored-file regression cases.
- First implementation run — **1 failed, 69 passed**; the pre-existing creation guard test exposed macOS birthtime backdating. Restored the registration birthtime guard before final verification.
- Final `/usr/local/bin/python3.9 -m pytest -q tests/test_xq_prune.py` — **70 passed in 44.00s**.
- `/usr/local/bin/python3.9 -m pytest -q tests/test_architecture.py` — **8 passed in 0.57s**.
- `git diff --check` — passed.
- Full suite is reserved for the lead, as specified by the brief.

## Lead runs

From the reconciled skill checkout, with pytest installed for the selected `python3`:

```sh
python3 -m pytest -q tests/test_xq_prune.py
python3 -m pytest -q
git diff --check
```

Independent review/verification and any commit remain the lead's responsibility.

## Acceptance

- Done: idle calculation uses creation and tracked/non-ignored untracked work-file mtimes, excluding Git metadata modification times and ignored paths.
- Done: failing-first temporary-Git regression cases cover status/index refresh, recent work-file protection and 1-hour pressure behavior.
- Done: maintenance implementation, tests and CHANGELOG updated; this notes file written in the mandated briefs directory.
- Done: final targeted tests (70 passed), architecture checks (8 passed) and whitespace check; Python 3.9 interpreter substitution documented above.
- Not done here: full suite, independent verification and commit (lead-owned).
