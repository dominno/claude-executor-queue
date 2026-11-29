# Cloud collection of done/blocked reports

The reproduced defect is missing explanations for tasks withheld by atomic batch validation.
`select_cloud_batches` intentionally rejects an entire envelope when any report or batch check fails.
Previously it returned only the original validation errors, leaving otherwise valid siblings at
`running` with no explanation attached to their IDs. The CLI already prints every returned error;
no report errors were lost between the adapter and CLI.

## Reproduction before the fix

Added the test before changing production code. The temporary Git fixture uses a local bare remote,
`cloud-envelope`, a pushed brief and pinned base, IDs c447 through c466, and one session branch,
`claude/cloud-batch-26`. Eighteen done reports have distinct implementation commits. Two reports are
blocked; c465 follows an attempted implementation and revert and reports its head as the pinned base.
Each report includes `{cmd,result}` test rows and extra session notes.

The valid batch already imported all 20 reports and repeated collection was idempotent. Thus a blocked
head equal to base is supported, and blocked reports do not participate in the distinct-done-head check.

Three variants failed the new per-task diagnostic assertion before the fix:

- Remove c465's head: only `PROBLEM c465: missing head; head missing or not an ancestor of session branch`
  appeared, followed by `cloud progress: running 20`. The other 19 IDs had no refusal explanation.
- Give two done reports the same canonical head, whose commit message names both IDs: only those two
  IDs received the distinct-head error; the other 18 had no refusal explanation.
- Keep only task, status, summary, tests and session notes in c465: only c465 received the missing-field,
  timestamp, base, head and branch errors; the other 19 had no refusal explanation.

Pre-fix run: `python3.9 -m pytest -q tests/test_xq.py -k cloud_collect_consumer_batch`:
**3 failed, 1 passed, 666 deselected** (51.86 seconds).

The consumer repository and original report blobs were not inspected. The brief alone does not establish
which validation error caused its incident. The literal output containing only the progress/Next lines
was not reproduced: this version prints the original offending report's error. The confirmed gap is
the missing explanation for every sibling withheld with it.

## Change and safety

The adapter now adds one `PROBLEM <id>: batch not collected: ...` line for each affected running task
that lacks its own `PROBLEM` line. It includes the original batch/global errors, identifying the
offending report IDs and their exact validation reasons. Missing reports also get a per-task problem
line while retaining the existing `MISSING` line. Explanations are built from the original errors so
they cannot recursively accumulate sibling explanations.

Accepted rows and batch eligibility are unchanged. No head, base, branch or timestamp is inferred for
incomplete reports. Pinned-base/fork checks, sensitive-history warnings, one-session-branch enforcement,
distinct canonical done heads, report limits, full-report hashing, ledger concurrency checks and atomic
batch writes remain in place. Unknown session notes are dropped from stored reports but remain covered
by the original report hash.

The regression checks every affected ID has exactly one problem line containing the cause, checks
ledger events remain unchanged on refusal, and verifies all 20 statuses, heads, full hashes and
repeat collection for the valid batch. Additional cases cover missing and foreign reports.

## Validation

The default Python 3.12 lacks pytest. A temporary virtual environment under `/private/tmp`, created
from the installed Python 3.9 with `--system-site-packages`, uses the already installed pytest 8.4.2.
No packages were downloaded. All fixture Git fetches/pushes use local file transport with hooks disabled.

With that temporary environment's `bin` directory prepended to `PATH` and
`PYTHONDONTWRITEBYTECODE=1`:

- `python3 -m pytest -q tests -k cloud`: **133 passed, 820 deselected** (217.67 seconds).
- `python3 -m pytest -q`: **952 passed, 1 failed** (1008.29 seconds); the failure is the sandbox
  restriction described below.
- `python3 -m pytest -q tests/test_architecture.py`: **8 passed**.
- `git diff --check`: passed.

The full suite's live-process integration test
`test_live_process_counts_find_real_agy_in_long_directory` fails because the sandbox denies `ps`:
`OSError: cannot read live processes: [Errno 1] Operation not permitted: 'ps'`.
An isolated rerun reproduced the same failure, and a direct `ps -axww -o stat=,ucomm=,args=` call
was also denied. Process discovery code was not changed for this task.

No repository commit, external network operation, or consumer-repository change was made.
