# xq-failed-reason: a failed finish records the real error
Domain: system
Result: Every `failed` finish that xq records (from `poll` of a failed Codex companion job or agy bridge job, and `finish --status failed` given no `--summary`) carries a summary with the exit code (or the executor's failure phase) and the last 20 lines of the job's log or stderr, redacted by xq's existing secret redaction and capped at 2,000 characters, instead of an empty summary or the brief's header.
Retires: none — new capability (richer finish summaries inside the existing finish event)

Context: the ai_video_studio creator chose option A of the daily-report advisor (Q-2026-11-23-advisor, 2026-11-30: "Przy nieudanym zakończeniu zapisywać w polu reason faktyczny błąd (kod wyjścia i ostatnie linie stderr)"): 27 failed finishes in one window had no readable cause, so the next analysis could not name a source. Code: `cmd_finish` in `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/record.py` (~line 25, `summary=(a.summary or '')[:2000]`) and the poll path in `cli/commands/executors.py` / `adapters/` that writes finish events for companion and agy jobs (find it with `rg -n "event='finish'|\"finish\"" .claude/skills/executor-queue/scripts`). Reuse the existing redaction helper (`rg -n "redact" .claude/skills/executor-queue/scripts`); never write raw environment values or tokens. When no log is readable, say "log unavailable: <path or reason>" (never an empty summary). Read `SKILL.md`, `tests/conftest.py`, `tests/test_architecture.py`. No network; do not commit.

1. Tests first in `tests/test_xq_failed_reason.py`: failed companion job with a log → summary has the exit code and the tail; a token-shaped line in the log is redacted; missing log → "log unavailable"; an explicit `--summary` is kept unchanged.
2. Implement; document one line in `SKILL.md` and `CHANGELOG.md`; run the focused tests and the architecture test.

## Acceptance
Files: `.claude/skills/executor-queue/scripts/executor_queue/cli/commands/record.py`, the poll/adapter module that records failed finishes, `.claude/skills/executor-queue/SKILL.md`, `CHANGELOG.md`, `tests/test_xq_failed_reason.py`, `xq-failed-reason-notes.md`
Checks: `python3 -m pytest tests/test_xq_failed_reason.py tests/test_architecture.py -q` (the lead runs the full suite)
Notes: `xq-failed-reason-notes.md`
