#!/bin/sh
# No-model demo of executor-queue: you play the executor. Run it in an empty folder:
#   XQ_SKILL=../claude-executor-queue/.claude/skills/executor-queue sh ../claude-executor-queue/docs/examples/try-no-model.sh
set -e
XQ_SKILL=${XQ_SKILL:?set XQ_SKILL to the installed .../skills/executor-queue folder}
git init -q -b main && git config user.name demo && git config user.email demo@example.invalid
echo 'print("hello")' > app.py && mkdir -p .agents/briefs
printf '# Task: greet\n\nResult: app.py greets by name.\n\n## Acceptance\n\nFiles: app.py\nChecks: python3 app.py\nNotes: none\n' > .agents/briefs/greet.md
git add -A && git commit -qm init
xq="python3 $XQ_SKILL/scripts/xq.py"
$xq init >/dev/null
echo '{"main": "main"}' > .agents/config.json
$xq worktree --id greet --brief .agents/briefs/greet.md
wt="$(cd .. && pwd)/$(basename "$PWD")-worktrees/greet"
$xq assign --id greet --executor codex --worktree "$wt" --brief .agents/briefs/greet.md
# the "executor" delivers commit A
echo 'print("hello, reviewer")' > "$wt/app.py" && git -C "$wt" commit -qam "greet: name the reader"
A=$(git -C "$wt" rev-parse HEAD)
$xq finish --id greet --status done --summary "edited by hand for the demo"
$xq verify --id greet --by you --verdict pass --head "$A" --evidence "python3 app.py prints the greeting"
# a new commit lands after the review, then Git merges it
echo 'print("hello, everyone")' > "$wt/app.py" && git -C "$wt" commit -qam "late change after review"
git merge --no-ff -q -m "Merge greet" codex/greet
echo "--- xq merge (expected: refused) ---"
$xq merge --id greet --commit "$(git rev-parse HEAD)" || echo "[exit $?] refused: the ledger keeps the review tied to $A"
