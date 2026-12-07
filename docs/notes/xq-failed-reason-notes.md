# xq-failed-reason

## Changes

- Failed companion polls retain the job's exit code when supplied, otherwise its phase, plus the last 20
  readable log lines. The installed companion's `logFile` and `errorMessage` fields are supported alongside
  `logPath`, `stderrPath`, inline stderr and `exitCode`. Relative log paths resolve against the recorded checkout.
- Confirmed failed companion status can finish even when the result command fails; its stderr is a fallback.
  Closed jobs retain their closure and use status/log diagnostics without adding a result query.
- Agy failed archives, checksummed failed results and explicit failed delegates record the diagnostic tail.
  Verified `Bridge diagnostics:` blocks take priority over a retained model answer when no separate log exists.
  Refusals retain their before-sending phase, `not_sent` and refusal path, with redacted log/refusal diagnostics.
- `finish --status failed` without `--summary` looks up diagnostics without recording poll events. Explicit
  summaries retain the existing behavior, including the 2,000-character limit and no executor query.
- Generated summaries redact before the character cap, preserve the exit/phase heading and the end of the
  diagnostic tail, and say `log unavailable: <path or reason>` for absent, empty or unreadable logs.
  Log reads use the existing safe regular-file opener, reject symlinks/special files, and do not read `.env*`.
- Added one documentation line each in `SKILL.md` and `CHANGELOG.md`; the skill remains within 125 lines.

Supporting runtime files beyond the named command/adapters are `port/runner.py` (extract and extend the existing
process-sample redaction for shared use, safe tail reading and bounded formatting) and `adapters/failed_reason.py`
(best-effort manual-finish lookup). These changes concern failed-finish summaries only; no pruning, stuck-task
or supersession behavior changes.

## Validation

- Tests were written first: the initial focused run produced **10 failed, 1 passed** against the old behavior.
- An expanded run of the focused tests, architecture, skill layout, closed-job polling, refusal handling and
  process-sample diagnostics passed: **40 passed in 19.75s**. Three additional focused cases then covered manual
  agy finishes and the installed companion's exception-message fallback.
- Broader related selection: `tests/test_xq.py -q -k 'poll or agy or delegate or process_sample or live_process_counts'`
  produced **157 passed, 2 failed, 513 deselected**. One failure exposed an extra result query for closed jobs;
  it was fixed and its test passed in the 40-test run. The other test,
  `test_live_process_counts_find_real_agy_in_long_directory`, cannot execute `ps` in this sandbox
  (`Operation not permitted`). No process-counting behavior was changed.
- Final required command:
  `PYTHONDONTWRITEBYTECODE=1 /Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3 -m pytest tests/test_xq_failed_reason.py tests/test_architecture.py -q`
  passed: **30 passed in 17.55s**.
- `git diff --check`: passed.

All pytest commands use `/Users/dominik/aurora_projects/ai_video_studio/courses/.venv/bin/python3` with
`PYTHONDONTWRITEBYTECODE=1`. All executors are faked; fixture Git remotes use the local file protocol. No network
access, dependency installation or commits were performed. The lead retains the full-suite check.
