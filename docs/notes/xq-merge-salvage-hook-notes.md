# Merge salvage and hook warnings

Implemented optional prune.salvage_command with the same config validation as
keep_if_command (argv list or quoted command string). Only merge cleanup invokes
it, after the keep check refuses, and only if no other open task shares the tree.
The command receives the worktree as its last argument, runs from the project
root without a shell, has empty stdin and a 30-second timeout.

A successful command triggers fresh worktree registration and safety checks,
including the keep check. Failure or timeout keeps the worktree and reports the
command failure; the merge event is already durable. Receipts include the parsed
salvage command and return code. Idle prune never salvages.

The Stop hook prints one WARN line per merged task whose recorded worktree
still exists; these warnings do not contribute to its blocking decision.

This checkout's tracked skill lives under .claude/skills/executor-queue;
.agents/skills/executor-queue is its symlink. The brief's skill/ path is absent.

Tests were added before implementation. The initial test invocation could not
start because /usr/local/bin/python3 has no pytest. Validation uses the available
courses virtual environment Python instead. Test coverage includes successful
salvage preserving output, nonzero/timeout failures, unsuccessful re-check,
missing configuration, another open task, idle prune, config validation, and
per-task nonblocking hook warnings.

Validation:
- Targeted prune and architecture suite: 122 passed (final-source run).
- git diff --check: passed.
- Full suite: 1289 passed, 1 failed in 1357.73s; existing
  test_live_process_counts_find_real_agy_in_long_directory
  fails because the sandbox denies ps (Operation not permitted). A focused rerun
  reproduced that environment limitation.
