# Codex Cloud reapply and second review fixes

## Result

`codex-cloud-apply` now creates `<worktree.branch_prefix><id>-<diff-sha256[:12]>`. If that branch already exists,
it chooses `-2`, `-3`, etc. This supports both changed and identical recollections without deleting earlier
branches or worktrees. The successful `seen` row records `worktree`, `cloud_applied_sha256` and
`cloud_applied_branch`; the submission's `branch` still names its original cloud base branch.

The requested/default worktree path must still be fresh. A second successful apply therefore needs a new
`--worktree` path while the first worktree exists. The configured default location is unchanged.

## Review fixes

- After a failed `git apply`, refused staged result, or exception during either step, remove only that apply's
  freshly created worktree (`git worktree remove --force`) and branch (`git branch -D`). Cleanup uses the hardened
  Git config and worktree environment. It never removes an earlier worktree or branch.
- If Git refuses cleanup, append a `seen` row with `worktree` and `cloud_apply_cleanup` containing the worktree,
  branch and error. Clear the applied hash and branch in this row so a refused delivery cannot pass verification.
  Emit a PROBLEM message and retain the original apply refusal. These records expose leftovers for inspection
  and cleanup; the existing prune safety rules still apply. No prune policy was relaxed.
- Resolve the candidate's parent before creating anything and refuse paths in or beneath the resolved primary
  checkout, including symlink aliases and missing intermediate directories.
- Sum `added` bytes per parsed path across diff sections before enforcing `codex_cloud.max_file_bytes`.
  Independent paths retain independent limits.
- Capture `codex cloud diff` stdout as bytes with stdin closed. Save and hash those bytes directly; give the same
  bytes to Git's parser. Decode only for xq's inspection and diagnostic messages. The new port helper keeps byte
  stdout on timeout/start failure and text stderr; text-based exec/status capture is unchanged.

Git remains the parser of record. Apply still reads and hashes the saved diff once, checks both parsers, sends
those same bytes on stdin, creates a fresh worktree at the recorded base, and checks staged paths and modes.
A pass still needs the collected hash to equal the applied hash.

## Validation

Regression tests were added before implementation. The initial focused run failed all 12 selected cases for
branch naming/recollection, apply cleanup, nested worktree paths, repeated sections and exact byte collection.
After correcting a test's refusal-message regex, both recollection cases again failed at the existing-branch
refusal. Four additional cases failed for unrecorded cleanup failures and the missing byte-capture helper.

The tests cover changed and unchanged recollections; retention of the first worktree; pinned-base behavior;
verification refusal for an old applied hash; retry after apply/staged failures; removal of an untracked symlink;
recording both worktree-removal and branch-deletion failures; direct and symlinked nested paths; two 600 KiB
sections for one path versus separate paths; exact CRLF, CR and non-UTF-8 collection/application; and byte output
on timeout/start failure. Existing hashed-stdin, parser, fresh-path, verification and merge tests remain in place.

Focused and architecture check: **101 passed in 94.59s** (no warnings):

```sh
/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3 -m pytest tests/test_xq_codex_cloud.py tests/test_architecture.py -q --tb=short --basetemp=/private/tmp/xq-reapply-green-1
```

`git diff --check` also passes. The explicit temporary directory avoids cleanup warnings from older pytest
directories outside this run; the first red runs using pytest's default temporary root encountered those warnings.

All work is local and uncommitted. Tests use the fake Codex CLI and local bare Git remotes; no network calls.
The lead retains the full-suite run.
