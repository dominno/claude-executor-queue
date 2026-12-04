"""Codex Cloud output parsers (ADAPTERS): the task id printed by `codex cloud exec` and the state printed by
`codex cloud status`.

The exact output of codex-cli 0.160.0 for these two commands was not observed before this was written (no
environment existed), so both parsers are deliberately conservative and live in this one module: adjust the
patterns here after the first real run (the raw output of every call is saved under .agents/review/codex-cloud/).
Anything that is not clearly one task id is no id; any status that is not clearly running, ready or failed is
'unknown', and 'unknown' never finishes a task.
"""

import json
import re

from ..core.state import JOB_RE


# A task link such as https://chatgpt.com/codex/tasks/task_e_6740... or a bare task_... token.
TASK_URL_RE = re.compile(r'https?://\S*?/codex/tasks/([A-Za-z0-9_-]{4,120})')
TASK_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9_-])(task_[A-Za-z0-9_-]{4,120})(?![A-Za-z0-9_-])')


def parse_cloud_task_id(text):
    """The one task id in exec output (task links first, then task_* tokens); None when there is none or more than
    one distinct id."""
    for pattern in (TASK_URL_RE, TASK_TOKEN_RE):
        found = list(dict.fromkeys(pattern.findall(text or '')))
        # A leading '-' could be read as an option by a later codex cloud call.
        if len(found) == 1 and JOB_RE.fullmatch(found[0]) and not found[0].startswith('-'):
            return found[0]
        if found:
            return None
    return None


# Normalized status words -> the state xq records. Words not listed here are 'unknown'.
CLOUD_STATUS_WORDS = {
    'running': ('pending', 'queued', 'running', 'in_progress', 'working', 'started', 'processing', 'submitted'),
    'ready': ('ready', 'completed', 'complete', 'succeeded', 'success', 'done', 'finished', 'applied'),
    'failed': ('failed', 'failure', 'error', 'errored', 'cancelled', 'canceled', 'rejected', 'timed_out', 'timeout'),
}
CLOUD_STATUS_STATES = {word: state for state, words in CLOUD_STATUS_WORDS.items() for word in words}
# "[READY] title" at the start of a line, or "status: ready" / "Status = in progress".
STATUS_BRACKET_RE = re.compile(r'^\s*\[([A-Za-z][A-Za-z _-]{0,30})\]', re.M)
STATUS_FIELD_RE = re.compile(r'^\s*status\s*[:=]\s*([A-Za-z][A-Za-z _-]{0,30}?)\s*$', re.M | re.I)


def status_word(value):
    return re.sub(r'[\s-]+', '_', value.strip().lower())


def status_labels(text):
    """Status words the output states explicitly: a JSON "status" field, [WORD] line prefixes, status: lines, or the
    whole output when it is one or two words."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get('status'), str):
        return [status_word(data['status'])]
    labels = STATUS_BRACKET_RE.findall(text) + STATUS_FIELD_RE.findall(text)
    if not labels and re.fullmatch(r'\s*[A-Za-z]+(?:[ _-][A-Za-z]+)?\s*', text):
        labels = [text]
    return list(dict.fromkeys(status_word(label) for label in labels))


def parse_cloud_status(text):
    """(state, label): state is 'running', 'ready', 'failed' or 'unknown'; label is the status text it came from
    ('' when none was found). Conflicting or unrecognized labels are 'unknown'."""
    labels = status_labels(text or '')
    states = {CLOUD_STATUS_STATES.get(label, 'unknown') for label in labels}
    if len(states) != 1:
        return 'unknown', ','.join(labels)[:80]
    return states.pop(), ','.join(labels)[:80]
