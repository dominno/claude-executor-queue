# Forced reconciliation reasons

`verify --force` and `merge --force` validate `--reason` before recording a decision.
Reasons must contain non-whitespace text and be 1–300 printable characters on one
line. They are preserved verbatim as the optional `force_reason` event field;
review evidence remains separate. Forced `verify --verdict superseded` retains the
reason on its resulting close event as well.

Task detail status and the text/JSON event stream expose the explanation using the
existing safe display rules. Replay accepts historical events without the field.
A new finish clears the prior review's reason along with its verdict; a new
assignment starts a fresh attempt as before.

The Stop hook scans historical verify/merge events, including closed tasks and
previous attempts, and emits a warning for each forced event lacking a reason.
These warnings never enter the hook's blocking problems list. Existing blocking
conditions retain their behavior. Other commands' force flags are unchanged.

Regression coverage includes missing, blank, oversized and multiline/control
character explanations, 1/300-character boundaries and Unicode, ledger round trips,
status/events display, forced merge without pass, and nonblocking legacy warnings.
Existing forced reconciliation fixtures now provide reasons.

## Validation

The default `/usr/local/bin/python3` lacks pytest and package installation is
unavailable because network DNS access is restricted. Python 3.9 at
`/usr/local/opt/python@3.9/bin/python3.9` has pytest installed. The focused run of `tests/test_xq_force_reason.py` and
`tests/test_xq_read_only.py` passed all 51 tests there (including all 18 new
force-reason cases). Full suite validation uses that interpreter.

The full 1,307-test collection was run in 16 pytest processes. It produced 1,301
passes and six failures: two processes loaded the assignment fixture before its
final correction (both covered by the subsequent 51-test passing run), three
short timing assertions failed under parallel load (all three passed on a
sequential rerun), and the existing live-process integration test
`test_live_process_counts_find_real_agy_in_long_directory` failed because this
sandbox denies `ps` with `Operation not permitted`. One additional ordinary-review
regression was added after collection and passed in the focused run. Thus all
1,307 runnable final tests passed across these runs; the remaining existing test
needs a host that permits process enumeration. No tests were skipped or weakened.
`git diff --check` also passed. The earlier sequential run started before fixture edits finished and was
superseded by the complete split run and targeted reruns. This sandbox denied
terminating that older process (`kill: operation not permitted`).
