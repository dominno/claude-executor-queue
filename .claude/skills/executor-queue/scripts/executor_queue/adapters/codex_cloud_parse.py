"""Codex Cloud output parsers (ADAPTERS): the JSONL events of `codex exec --cloud --json` (and `exec resume --cloud`)
and the XQ-RESULT line xq asks the task to end with.

Observed with codex-cli 0.179.0: thread.started (thread_id), turn.started, item.completed (item.type agent_message,
item.phase commentary|final_answer, item.text), turn.completed, with plain text lines in between. The parsers are
conservative: what is not clearly a thread id is no id, and an answer without exactly one valid XQ-RESULT is unknown,
which never finishes a task.
"""

import json
import re

from ..core.util import short_reason


THREAD_ID_RE = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
FULL_SHA_RE = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
RESULT_MARK = 'XQ-RESULT:'
RESULT_STATES = ('done', 'failed', 'blocked')
RESULT_SUMMARY_MAX = 1500
ACTIVE_TURN = 'already has an active turn'


def exec_event(line):
    """One JSONL event ({'type': ...}) or None for any other line."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get('type'), str) else None


def exec_events(text):
    return [event for event in map(exec_event, (text or '').splitlines()) if event]


def event_thread(event):
    """The thread id a thread.started event names, or None."""
    value = event.get('thread_id') if event['type'] == 'thread.started' else None
    return value if isinstance(value, str) and THREAD_ID_RE.fullmatch(value) else None


def started_threads(events):
    """Distinct thread ids, in order."""
    return list(dict.fromkeys(filter(None, map(event_thread, events))))


def turn_state(events):
    """(turn started, an item completed after it, turn failed)."""
    kinds = [event['type'] for event in events]
    started = 'turn.started' in kinds
    return started, started and 'item.completed' in kinds[kinds.index('turn.started'):], 'turn.failed' in kinds


def final_text(events):
    """The text of the last final_answer message, or None."""
    items = [event.get('item') for event in events if event['type'] == 'item.completed']
    texts = [item.get('text') for item in items if isinstance(item, dict) and
             item.get('type') == 'agent_message' and item.get('phase') == 'final_answer']
    return texts[-1] if texts and isinstance(texts[-1], str) else None


def parse_result(text):
    """(report, None) from the one XQ-RESULT line of a final answer, else (None, why it is unknown). A report is
    {'status', 'head' (full sha or None), 'summary'}; a done report needs a head."""
    if text is None:
        return None, 'no final answer'
    lines = [line.strip().strip('`').strip() for line in text.splitlines()]
    found = list(dict.fromkeys(line[len(RESULT_MARK):].strip() for line in lines if line.startswith(RESULT_MARK)))
    if len(found) != 1:
        return None, '{} XQ-RESULT lines in the final answer'.format(len(found) or 'no')
    try:
        data = json.loads(found[0])
    except (ValueError, RecursionError):
        return None, 'XQ-RESULT is not JSON'
    if not isinstance(data, dict) or data.get('status') not in RESULT_STATES:
        return None, 'XQ-RESULT has no status done, failed or blocked'
    head = data.get('head')
    if head is not None and not (isinstance(head, str) and FULL_SHA_RE.fullmatch(head)):
        return None, 'XQ-RESULT head is not a full commit sha or null'
    if data['status'] == 'done' and head is None:
        return None, 'XQ-RESULT is done without a head'
    summary = data.get('summary')
    return dict(status=data['status'], head=head,
                summary=short_reason(summary, RESULT_SUMMARY_MAX) if isinstance(summary, str) else ''), None


def active_turn(result):
    """True when resume refused because the thread still works (nothing was sent). Only the CLI's own error text
    counts, never something an agent wrote."""
    events = exec_events(result.stdout)
    if not result.returncode or any(event['type'].startswith(('turn.', 'item.')) for event in events):
        return False
    return ACTIVE_TURN in result.stderr or ACTIVE_TURN in result.stdout
