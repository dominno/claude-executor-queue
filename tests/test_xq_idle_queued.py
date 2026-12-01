"""idle_alert_queued: the Stop hook blocks for a listed executor only with a free slot AND a queued item; an empty
queue is one non-blocking stderr line."""
import pytest

from test_xq_out_of_box import o  # noqa: F401  (shared repo fixture)


def run(o, task, executor='agy'):
    assert o.cli('assign', '--id', task, '--executor', executor, '--brief', o.brief(task), '--force') == 0


def queue_item(o, task, executor='agy'):
    assert o.cli('assign', '--id', task, '--executor', executor, '--brief', o.brief(task), '--queued') == 0


def test_queued_item_with_free_slot_blocks(o, capsys):
    o.configure(idle_alert_queued=['agy'])
    queue_item(o, 'q1')
    capsys.readouterr()
    assert o.cli('hook') == 2
    assert 'agy idle; next queued item q1' in capsys.readouterr().err


def test_empty_queue_warns_without_blocking(o, capsys):
    o.configure(idle_alert_queued=['agy'])
    capsys.readouterr()
    assert o.cli('hook') == 0
    err = capsys.readouterr().err
    assert err.count('agy idle; no queued item (idle_alert_queued: warning only)') == 1


def test_full_slots_print_nothing(o, capsys):
    o.configure(idle_alert_queued=['agy'], limits={'agy': 1})
    run(o, 'r1')
    queue_item(o, 'q1')
    capsys.readouterr()
    assert o.cli('hook') == 0
    assert 'idle' not in capsys.readouterr().err


def test_queued_item_is_never_throttled(o, capsys):
    o.configure(idle_alert_queued=['agy'], idle_block_every='1h')
    queue_item(o, 'q1')
    assert o.cli('hook') == 2 and o.cli('hook') == 2
    assert 'throttled' not in capsys.readouterr().err


def test_keep_busy_wins_when_in_both_lists(o, capsys):
    o.configure(idle_alert_queued=['agy'], keep_busy=['agy'])
    capsys.readouterr()
    assert o.cli('hook') == 2
    err = capsys.readouterr().err
    assert 'agy idle; no queued item; pause or review keep_busy configuration' in err
    assert 'warning only' not in err


def test_unlisted_agy_with_queue_is_still_silent(o, capsys):
    o.configure()
    queue_item(o, 'q1')
    capsys.readouterr()
    assert o.cli('hook') == 0


@pytest.mark.parametrize('value', ['agy', ['nobody'], [1]])
def test_invalid_config_is_rejected(o, value):
    o.configure(idle_alert_queued=value)
    with pytest.raises(SystemExit, match='invalid .agents/config.json'):
        o.cli('hook')


def test_unverified_work_is_reported_first(o, capsys):
    o.configure(idle_alert_queued=['agy'], limits={'agy': 2})
    queue_item(o, 'q1')
    o.cli('assign', '--id', 'c1', '--executor', 'agy', '--brief', o.brief('c1'))
    o.cli('finish', '--id', 'c1', '--status', 'done')
    capsys.readouterr()
    assert o.cli('hook') == 2
    err = capsys.readouterr().err
    assert err.index('finished but not verified: c1') < err.index('agy idle')
