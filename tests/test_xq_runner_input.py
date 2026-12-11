"""Text sent on a child's stdin never deadlocks the runner, however large (pipe input hung gate-commit on macOS)."""
from pathlib import Path
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parents[1] / '.claude/skills/executor-queue/scripts'

PROBE = """
import sys
sys.path.insert(0, sys.argv[1])
from executor_queue.port import runner
data = ''.join('%040x\\n' % i for i in range(100000))
text = runner.run(['cat'], input=data, timeout=20)
raw = runner.run_input(['cat'], data.encode(), timeout=20)
print(text.returncode, text.stdout == data, raw.returncode, raw.stdout == data)
"""


def test_large_input_round_trips_without_deadlock():
    # 4 MB through `cat`: with pipe input, communicate() blocked in os.write while cat blocked on a full stdout pipe.
    out = subprocess.run([sys.executable, '-c', PROBE, str(SCRIPTS)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ['0', 'True', '0', 'True']


def test_input_still_respects_timeout():
    sys.path.insert(0, str(SCRIPTS))
    from executor_queue.port import runner
    result = runner.run([sys.executable, '-c', 'import time; time.sleep(5)'], input='x\n', timeout=0.5)
    assert result.returncode == 1 and 'timed out' in result.stderr
