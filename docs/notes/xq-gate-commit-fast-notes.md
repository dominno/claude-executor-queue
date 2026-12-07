# gate-commit bounded object lookup

`gate_history` now sends only the deduplicated candidate SHAs to one
`git cat-file --batch-check=%(objectname)` process on stdin. Existing objects return
bare SHAs; `<sha> missing` responses are excluded by intersection with the candidate
set. The existing `git log --ignore-missing --format=%H %T %P` query still reads the
trees and ancestry edges. There is no object-store enumeration or Git process per
ledger task. Verdict, ancestry, tree, and status-tail decision code is unchanged.
Batch lookup errors stop the gate before the history query.

Supporting scope addition: `port/runner.py` gained an optional text `input` argument
forwarded to `subprocess.run`. Its default remains `None`; existing callers retain
their behavior. This is needed to feed the candidate list on stdin and keep that
list out of the command-line size limit. All process creation remains in PORT.

The argv-recording regression was added first and failed against the original
`--batch-all-objects` call for both 1 and 5,000 stale heads. It now verifies one
candidate-only stdin batch and one history query, rejects object enumeration and
per-task Git calls, and checks that missing heads never reach the history query.
Additional coverage checks a valid passed descendant alongside a missing head and
failure of the candidate lookup. All pre-existing gate tests are unchanged.

Validation on 2026-12-02, offline, using the existing Python 3.12.8 environment:

- `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_xq_gate_commit.py tests/test_architecture.py -q --tb=short`:
  **35 passed in 17.03 s**.
- `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_xq.py -q -k git_runs_without_optional_locks --tb=short`:
  **1 passed, 671 deselected in 2.07 s**, checking the runner's existing Git environment behavior.
- `git diff --check`: passed.

The login-shell Python has no pytest; checks used the installed environment on the
inherited PATH through a non-login Bash shell. No dependencies were installed.

End-to-end timing includes Python startup and ledger replay. Each case used three
fresh CLI invocations against a temporary repository with a pending merge, an
unverified incoming head, and the indicated number of distinct missing passed
ledger heads. Every invocation correctly returned 1 with `no matching task`.
The unrelated blobs were packed using local `git fast-import`; Git was Apple Git
2.39.2. These are local synthetic measurements, not the lead's ai_video_studio probe.

| Unrelated packed blobs | Stale ledger heads | CLI seconds (three runs) | Median seconds |
| ---: | ---: | --- | ---: |
| 0 | 50 | 0.238, 0.230, 0.252 | 0.238 |
| 0 | 5,000 | 0.450, 0.495, 0.494 | 0.494 |
| 100,000 | 50 | 0.238, 0.232, 0.233 | 0.233 |
| 100,000 | 5,000 | 0.462, 0.459, 0.453 | 0.459 |

The brief reports roughly 33 seconds for the original real-repository merge and
commit. The lead retains the real ai_video_studio timing check; this work did not
open that checkout or run a merge there. No network operations or delivery commits
were made. Test and benchmark commits were confined to temporary fixture repositories.
