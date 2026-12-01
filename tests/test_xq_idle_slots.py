"""Stop hook: an executor with a free slot and queued work (or keep_busy) is idle, and a ready queued item is never
throttled by idle_block_every."""
import pytest

from test_xq_out_of_box import o  # noqa: F401  (shared repo fixture)


def run(o, task, executor='codex'):
    assert o.cli('assign', '--id', task, '--executor', executor, '--brief', o.brief(task), '--force') == 0


def queue_item(o, task, executor='codex'):
    assert o.cli('assign', '--id', task, '--executor', executor, '--brief', o.brief(task), '--queued') == 0


def test_one_of_three_slots_running_with_queued_item_is_idle(o, capsys):
    o.configure(limits={'codex': 3})
    run(o, 'r1')
    queue_item(o, 'q1')
    capsys.readouterr()
    assert o.cli('hook') == 2
    assert 'codex idle; 2 of 3 slots free; next queued item q1' in capsys.readouterr().err


def test_all_slots_running_is_not_idle(o, capsys):
    o.configure(limits={'codex': 3})
    for n in range(3):
        run(o, 'r%d' % n)
    queue_item(o, 'q1')
    capsys.readouterr()
    assert o.cli('hook') == 0
    assert 'idle' not in capsys.readouterr().err


def test_queued_item_is_never_throttled(o, capsys):
    o.configure(limits={'codex': 3}, idle_block_every='1h')
    run(o, 'r1')
    queue_item(o, 'q1')
    assert o.cli('hook') == 2 and o.cli('hook') == 2
    assert 'throttled' not in capsys.readouterr().err


def test_keep_busy_without_queue_is_still_throttled(o, capsys):
    o.configure(keep_busy=['codex'], limits={'codex': 3}, idle_block_every='1h')
    run(o, 'r1')
    capsys.readouterr()
    assert o.cli('hook') == 2
    assert 'codex idle; 2 of 3 slots free; no queued item' in capsys.readouterr().err
    assert o.cli('hook') == 0
    assert 'idle reminder throttled' in capsys.readouterr().err


def test_missing_limit_falls_back_to_default(o, capsys):
    o.configure()
    run(o, 'r1')
    queue_item(o, 'q1')
    capsys.readouterr()
    assert o.cli('hook') == 2
    assert 'codex idle; 1 of 2 slots free; next queued item q1' in capsys.readouterr().err


def test_executor_without_a_default_limit_counts_one_slot(o, capsys):
    o.configure(keep_busy=['cloud'])
    assert o.cli('hook') == 2
    assert 'cloud idle' in capsys.readouterr().err


def test_unverified_work_is_reported_first_and_not_throttled(o, capsys):
    o.configure(limits={'codex': 3}, idle_block_every='1h')
    run(o, 'r1')
    queue_item(o, 'q1')
    o.cli('assign', '--id', 'a1', '--executor', 'agy', '--brief', o.brief('a1'))
    o.cli('finish', '--id', 'a1', '--status', 'done')
    capsys.readouterr()
    assert o.cli('hook') == 2
    err = capsys.readouterr().err
    assert err.index('finished but not verified: a1') < err.index('codex idle')
