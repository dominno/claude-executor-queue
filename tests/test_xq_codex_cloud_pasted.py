"""codex-cloud --pasted: a Codex Cloud batch the user pasted by hand. assign --pasted moves the queued task to
running, cloud-collect --branch codex/... imports it from per-task status files (claim protocol) or, for runs before
the protocol, from task-id commit prefixes; verify and merge then work as for cloud tasks. Offline: the remote is a
local bare repository and the fake `codex` binary records any call (none is expected)."""
import json
from types import SimpleNamespace

import pytest

from test_xq_codex_cloud import c  # noqa: F401  (the fixture this module builds on)


B2 = 'codex/cloud-batch-02'
B3 = 'codex/cloud-batch-03'


@pytest.fixture
def p(c):  # noqa: F811
    def queue(*ids):
        for tid in ids:
            assert c.assign(tid, '--queued') == 0

    def paste(tid, branch=B3, *extra):
        return c.cli('assign', '--id', tid, '--executor', 'codex-cloud', '--pasted', '--branch', branch, *extra)

    def status_json(tid, branch, base, head, fields):
        data = dict(task=tid, status='done', summary='Delivered ' + tid,
                    tests=[{'cmd': 'python3 -m pytest -q', 'result': '3 passed'}], head=head, base=base,
                    utc='2026-12-07T10:00:00Z', branch=branch, blocker=None)
        data.update(fields)
        return data

    def write_commit(path, text, message):
        target = c.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        c.git('add', path)
        c.git('commit', '-q', '-m', message)
        return c.git('rev-parse', 'HEAD')

    def push_batch(branch, steps, start=None, cloud_base=None):
        """Build and push branch from start (default: the fixture base). Steps: ('claim', run id),
        ('impl', id[, subject]), ('status', id, fields), ('batchfile', name, data), ('done',),
        ('file', path, text, subject), ('empty', trailer paragraph). Returns (implementation heads by id, branch tip)."""
        start = start or c.base
        c.git('checkout', '-q', '-B', 'work-batch', start)
        heads = {}
        for step in steps:
            kind = step[0]
            if kind == 'claim':
                c.git('commit', '-q', '--allow-empty', '-m', 'batch: claim', '-m',
                      'Cloud-Run: {}\nCloud-Run-Id: {}\nCloud-Base: {}'.format(branch, step[1], cloud_base or start))
            elif kind == 'impl':
                tid = step[1]
                heads[tid] = write_commit('src/' + tid + '.txt', tid + '\n',
                                          step[2] if len(step) > 2 else tid + ': implement')
            elif kind == 'status':
                tid, fields = step[1], step[2]
                head = fields.pop('head', None) or heads.get(tid) or c.git('rev-parse', 'HEAD')
                data = status_json(tid, branch, cloud_base or start, head, fields)
                write_commit('.agents/cloud-status/' + tid + '.json', json.dumps(data), 'status ' + tid)
            elif kind == 'batchfile':
                write_commit('.agents/cloud-status/' + step[1] + '.json', json.dumps(step[2]), 'batch file')
            elif kind == 'file':
                write_commit(step[1], step[2], step[3])
            elif kind == 'done':
                c.git('commit', '-q', '--allow-empty', '-m', 'batch: done', '-m', 'Cloud-Done: ' + branch)
            elif kind == 'empty':
                c.git('commit', '-q', '--allow-empty', '-m', 'batch: note', '-m', step[1])
        tip = c.git('rev-parse', 'HEAD')
        c.git('push', '-q', '--force', 'origin', 'HEAD:refs/heads/' + branch)
        c.git('checkout', '-q', 'main')
        c.git('branch', '-q', '-D', 'work-batch')
        return heads, tip

    def collect(branch=B3, *extra):
        return c.cli('cloud-collect', '--branch', branch, *extra)

    def full_batch(ids=('a', 'b'), branch=B3):
        steps = [('claim', 'run-3')]
        for tid in ids:
            steps += [('impl', tid), ('status', tid, {})]
        steps += [('batchfile', 'batch-03', {'batch': 3, 'tasks': list(ids)}), ('done',)]
        return push_batch(branch, steps)

    def ledger_rows():
        return c.xq.events(c.repo)

    return SimpleNamespace(**locals())


# --- assign --pasted ------------------------------------------------------------------------------------------------

def test_pasted_moves_a_queued_task_to_running_without_submitting(p, capsys):
    c = p.c
    c.configure(keep_busy=['codex-cloud'])
    p.queue('a')
    assert c.cli('hook') == 2
    assert 'codex-cloud idle; next queued item a' in capsys.readouterr().err
    assert p.paste('a', B3) == 0
    out = capsys.readouterr().out
    assert 'cloud-collect --branch ' + B3 in out
    task = c.state('a')
    assert task['status'] == 'running' and task['pasted'] is True and task['branch'] == B3
    assert task['pasted_at'].endswith('Z') and task['brief'].endswith('.agents/briefs/greet.md')
    assert c.calls() == []  # nothing submitted
    assert c.cli('hook') == 0
    assert 'codex-cloud idle' not in capsys.readouterr().err


def test_pasted_is_not_limited_by_the_submit_slot(p):
    c = p.c
    c.configure(limits={'codex-cloud': 1})
    p.queue('a', 'b', 'c3')
    for tid in ('a', 'b', 'c3'):
        assert p.paste(tid) == 0
    assert all(c.state(t)['status'] == 'running' for t in ('a', 'b', 'c3'))


def test_pasted_refuses_an_unrecorded_id(p):
    # Only a queued task moves to running: a mistyped id must not become a phantom running task.
    c = p.c
    for extra in ((), ('--brief', '.agents/briefs/greet.md')):
        with pytest.raises(SystemExit, match='not recorded; queue it first'):
            p.paste('fresh', B3, *extra)
    assert c.state('fresh') == {}


def test_pasted_brief_overrides_the_queued_brief(p):
    c = p.c
    p.queue('a')
    other = c.repo / '.agents/briefs/other.md'
    other.write_text((c.repo / '.agents/briefs/greet.md').read_text(encoding='utf-8'), encoding='utf-8')
    assert p.paste('a', B3, '--brief', '.agents/briefs/other.md') == 0
    assert c.state('a')['brief'].endswith('.agents/briefs/other.md')


@pytest.mark.parametrize('extra, message', [
    (('--submit',), 'cannot be combined'),
    (('--dry-run',), 'cannot be combined'),
    (('--queued',), 'cannot be combined'),
    (('--job', 'x'), 'takes no --job'),
])
def test_pasted_refuses_launch_options(p, extra, message):
    p.queue('a')
    with pytest.raises(SystemExit, match=message):
        p.paste('a', B3, *extra)
    assert p.c.state('a')['status'] == 'queued'


def test_pasted_needs_branch_and_branch_needs_pasted(p):
    c = p.c
    p.queue('a')
    with pytest.raises(SystemExit, match='--branch'):
        c.cli('assign', '--id', 'a', '--executor', 'codex-cloud', '--pasted')
    with pytest.raises(SystemExit, match='--pasted'):
        c.cli('assign', '--id', 'a', '--executor', 'codex-cloud', '--branch', B3, '--brief', '.agents/briefs/greet.md')
    for branch in ('claude/x', 'main', 'codex/', '-x'):
        with pytest.raises(SystemExit):
            p.paste('a', branch)
    assert c.state('a')['status'] == 'queued'


def test_pasted_applies_only_to_codex_cloud(p):
    c = p.c
    with pytest.raises(SystemExit, match='codex-cloud'):
        c.cli('assign', '--id', 'x', '--executor', 'agy', '--brief', '.agents/briefs/greet.md', '--pasted',
              '--branch', B3)


@pytest.mark.parametrize('executor', ['codex', 'agy'])
def test_pasted_refuses_a_queued_task_of_another_executor(p, executor):
    c = p.c
    assert c.cli('assign', '--id', 'x', '--executor', executor, '--brief', '.agents/briefs/greet.md',
                 '--queued') == 0
    with pytest.raises(SystemExit, match='executor ' + executor):
        p.paste('x')
    task = c.state('x')
    assert task['status'] == 'queued' and task['executor'] == executor and not task.get('pasted')


def test_pasted_rechecks_the_task_under_the_ledger_lock(p, monkeypatch):
    # The task can change between the unlocked prepare and the locked record: record_assign checks it again.
    c = p.c
    adapter = c.xq.module_of('CodexCloudAdapter').CodexCloudAdapter
    monkeypatch.setattr(adapter, 'prepare_paste', staticmethod(
        lambda root, a: dict(pasted=True, pasted_at='2026-12-07T10:00:00Z', branch=a.branch)))
    assert c.cli('assign', '--id', 'x', '--executor', 'codex', '--brief', '.agents/briefs/greet.md',
                 '--queued') == 0
    with pytest.raises(SystemExit, match='executor codex'):
        p.paste('x', B3, '--brief', '.agents/briefs/greet.md')
    with pytest.raises(SystemExit, match='not recorded'):
        p.paste('fresh', B3, '--brief', '.agents/briefs/greet.md')
    assert c.state('x')['status'] == 'queued' and c.state('fresh') == {}


def test_pasted_refuses_a_running_or_submitted_task_and_reserves_the_id(p):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    with pytest.raises(SystemExit, match='queued'):
        p.paste('a')
    c.respond('exec', out='https://chatgpt.com/codex/tasks/task_e_1\n')
    with pytest.raises(SystemExit):
        c.assign('a', '--submit')
    assert c.calls('exec') == []


def test_assign_without_brief_still_needs_one(p):
    with pytest.raises(SystemExit, match='--brief'):
        p.c.cli('assign', '--id', 'x', '--executor', 'codex')


# --- poll -----------------------------------------------------------------------------------------------------------

def test_poll_never_contacts_codex_for_a_pasted_task(p, capsys):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    capsys.readouterr()
    assert c.cli('poll', '--id', 'a') == 0
    assert 'cloud-collect --branch ' + B3 in capsys.readouterr().out
    assert c.cli('poll', '--executor', 'codex-cloud') == 0
    with pytest.raises(SystemExit, match='cloud-collect'):
        c.cli('poll', '--id', 'a', '--wait')
    assert c.calls() == []
    assert c.state('a')['status'] == 'running'


# --- cloud-collect: runs before the claim protocol (batch 02) -------------------------------------------------------

def test_legacy_batch_collects_task_id_commit_prefixes(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a', B2) == 0 and p.paste('b', B2) == 0
    heads, tip = p.push_batch(B2, [('impl', 'a', 'a: first part'), ('impl', 'b', 'b: implement'),
                                   ('file', 'src/a2.txt', 'more\n', 'a: second part')])
    capsys.readouterr()
    assert p.collect(B2) == 0
    out = capsys.readouterr().out
    a, b = c.state('a'), c.state('b')
    assert a['status'] == b['status'] == 'done'
    assert a['head'] == tip  # the newest commit whose subject starts with the id
    assert b['head'] == heads['b']
    assert a['base'] == b['base'] == c.base
    assert a['cloud_collected'] == 'commit-prefix' and a['branch'] == B2
    assert a['observation']['state'] == 'done'
    assert 'a' in out and 'commit-prefix' in out
    # Collecting again changes nothing.
    rows = len(p.ledger_rows())
    assert p.collect(B2) == 0
    assert len(p.ledger_rows()) == rows


def test_legacy_batch_leaves_tasks_without_a_commit_running(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a', B2) == 0 and p.paste('b', B2) == 0
    p.push_batch(B2, [('impl', 'a')])
    capsys.readouterr()
    assert p.collect(B2) == 0
    assert 'PENDING b' in capsys.readouterr().out
    assert c.state('a')['status'] == 'done' and c.state('b')['status'] == 'running'


def test_status_file_after_a_prefix_collection_is_reported(p, capsys):
    c = p.c
    p.queue('a')
    assert p.paste('a', B2) == 0
    heads, _ = p.push_batch(B2, [('impl', 'a')])
    assert p.collect(B2) == 0
    assert c.state('a')['cloud_collected'] == 'commit-prefix'
    p.push_batch(B2, [('impl', 'a'), ('status', 'a', {'status': 'failed', 'summary': 'tests fail',
                                                      'head': heads['a']})])
    rows = len(p.ledger_rows())
    capsys.readouterr()
    assert p.collect(B2) == 0
    out = capsys.readouterr().out
    assert 'CHANGED a' in out and 'failed' in out and 'commit-prefix' in out
    assert len(p.ledger_rows()) == rows and c.state('a')['status'] == 'done'


def test_prefix_needs_a_whole_task_id(p):
    c = p.c
    p.queue('a')
    assert p.paste('a', B2) == 0
    p.push_batch(B2, [('impl', 'ab', 'a-b: something else'), ('impl', 'x', 'about a')])
    assert p.collect(B2) == 0
    assert c.state('a')['status'] == 'running'


# --- cloud-collect: claim protocol (batch 03 onward) ----------------------------------------------------------------

def test_claim_without_cloud_done_collects_nothing_and_records_the_claim(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a') == 0 and p.paste('b') == 0
    _, _ = p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {})])
    capsys.readouterr()
    assert p.collect() == 0
    out = capsys.readouterr().out
    assert 'Cloud-Done' in out
    for tid in ('a', 'b'):
        task = c.state(tid)
        assert task['status'] == 'running'
        assert task['cloud_run_id'] == 'run-3' and task['cloud_claim_at'].endswith('Z')
        assert len(task['cloud_claim']) == 40


def test_claim_protocol_collects_status_files_after_cloud_done(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a') == 0 and p.paste('b') == 0
    heads, _ = p.push_batch(B3, [
        ('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}),
        ('status', 'b', {'status': 'blocked', 'summary': 'needs a secret', 'blocker': 'API key missing'}),
        ('batchfile', 'batch-03', {'batch': 3, 'tasks': ['a', 'b']}), ('done',)])
    capsys.readouterr()
    assert p.collect() == 0
    out = capsys.readouterr().out
    a, b = c.state('a'), c.state('b')
    assert a['status'] == 'done' and a['head'] == heads['a'] and a['base'] == c.base
    assert a['tests'] == [{'cmd': 'python3 -m pytest -q', 'result': '3 passed'}]
    assert a['report']['task'] == 'a' and a['report_sha256'] and a['cloud_collected'] == 'status-file'
    assert a['cloud_run_id'] == 'run-3' and a['cloud_done']
    assert b['status'] == 'blocked' and b['report']['blocker'] == 'API key missing'
    assert 'foreign' not in out  # the batch file is not a task


def test_claim_protocol_never_falls_back_to_the_prefix(p, capsys):
    # A claimed run that skipped a report broke the protocol: its task-id commit is not a delivery.
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a') == 0 and p.paste('b') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}), ('impl', 'b'), ('done',)])
    capsys.readouterr()
    assert p.collect() == 1
    out = capsys.readouterr().out
    assert 'MISSING b' in out and 'no status file' in out and 'nothing recorded' in out
    assert c.state('a')['status'] == c.state('b')['status'] == 'running'


def test_cloud_done_with_a_missing_task_is_a_problem_and_records_nothing(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a') == 0 and p.paste('b') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}), ('done',)])
    capsys.readouterr()
    assert p.collect() == 1
    assert 'MISSING b' in capsys.readouterr().out
    assert c.state('a')['status'] == c.state('b')['status'] == 'running'


@pytest.mark.parametrize('fields, reason', [
    ({'task': 'other'}, 'task mismatch'),
    ({'status': 'finished'}, 'invalid status'),
    ({'base': '0' * 40}, 'base mismatch'),
    ({'branch': 'codex/elsewhere'}, 'branch mismatch'),
    ({'utc': 'yesterday'}, 'utc'),
    ({'blocker': 7}, 'blocker'),
])
def test_invalid_status_file_is_a_problem(p, capsys, fields, reason):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', fields), ('done',)])
    capsys.readouterr()
    assert p.collect() == 1
    assert reason in capsys.readouterr().out
    assert c.state('a')['status'] == 'running'


def test_status_file_of_a_queued_task_asks_for_paste(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}), ('impl', 'b'), ('status', 'b', {}),
                      ('done',)])
    capsys.readouterr()
    assert p.collect() == 1
    out = capsys.readouterr().out
    assert 'PROBLEM b' in out and '--pasted' in out
    assert c.state('a')['status'] == 'running'


def test_status_files_carried_over_from_main_are_ignored(p, capsys):
    c = p.c
    # An earlier batch's merged status file is in the base: not part of this run.
    (c.repo / '.agents/cloud-status').mkdir(parents=True)
    (c.repo / '.agents/cloud-status/old.json').write_text('{"task": "old"}', encoding='utf-8')
    c.git('add', '.agents/cloud-status/old.json')
    c.git('commit', '-q', '-m', 'old batch')
    c.git('push', '-q', 'origin', 'main')
    start = c.git('rev-parse', 'HEAD')
    p.queue('a')
    assert p.paste('a') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}), ('done',)], start=start)
    capsys.readouterr()
    assert p.collect() == 0
    assert 'old' not in capsys.readouterr().out
    assert c.state('a')['base'] == start


def test_claim_base_must_be_an_ancestor(p, capsys):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}), ('done',)], cloud_base='1' * 40)
    capsys.readouterr()
    assert p.collect() == 1
    assert 'Cloud-Base' in capsys.readouterr().out
    assert c.state('a')['status'] == 'running'


def test_codex_branch_collect_refuses_discover_and_batch(p):
    with pytest.raises(SystemExit, match='--branch'):
        p.c.cli('cloud-collect', '--branch', B3, '--discover')
    with pytest.raises(SystemExit, match='--batch'):
        p.c.cli('cloud-collect', '--branch', B3, '--batch', 'x')


def test_diff_commands_refuse_a_pasted_task(p, tmp_path):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}), ('done',)])
    assert p.collect() == 0
    with pytest.raises(SystemExit, match='cloud-collect'):
        c.cli('codex-cloud-collect', '--id', 'a')
    with pytest.raises(SystemExit, match='cloud-collect'):
        c.cli('codex-cloud-apply', '--id', 'a', '--worktree', str(tmp_path / 'wt'))


# --- verify and merge as for cloud tasks ---------------------------------------------------------------------------

def test_verify_and_merge_work_as_for_cloud_tasks(p, capsys):
    c = p.c
    p.queue('a', 'b')
    assert p.paste('a') == 0 and p.paste('b') == 0
    heads, tip = p.full_batch(('a', 'b'))
    assert p.collect() == 0
    # The second task's range holds the first task's status file and the claim: collected, so not sensitive.
    assert c.cli('verify', '--id', 'b', '--by', 'reader', '--verdict', 'pass', '--evidence', 'pytest: 3 passed') == 0
    assert c.state('b')['verified_head'] == heads['b']
    assert c.cli('verify', '--id', 'a', '--by', 'reader', '--verdict', 'pass', '--evidence', 'pytest: 3 passed') == 0
    with pytest.raises(SystemExit, match='different reader'):
        c.cli('verify', '--id', 'a', '--by', 'codex-cloud', '--verdict', 'pass', '--evidence', 'x')
    c.git('merge', '-q', '--no-ff', '-m', 'merge batch 03', tip)
    merge = c.git('rev-parse', 'HEAD')
    capsys.readouterr()
    assert c.cli('merge', '--id', 'b', '--commit', merge) == 0
    assert 'status commit' in capsys.readouterr().out
    assert c.state('b')['merged'] == merge
    # a's head is followed by b's implementation: reviewed separately, so merge asks for it.
    with pytest.raises(SystemExit, match='not part of verified head'):
        c.cli('merge', '--id', 'a', '--commit', merge)


def test_merge_refuses_an_empty_commit_naming_another_branch(p):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    _, tip = p.push_batch(B3, [('claim', 'run-3'), ('impl', 'a'), ('status', 'a', {}),
                               ('empty', 'Cloud-Done: codex/elsewhere'), ('done',)])
    assert p.collect() == 0
    assert c.cli('verify', '--id', 'a', '--by', 'reader', '--verdict', 'pass', '--evidence', 'pytest: 3 passed') == 0
    c.git('merge', '-q', '--no-ff', '-m', 'merge batch 03', tip)
    with pytest.raises(SystemExit, match='not part of verified head'):
        c.cli('merge', '--id', 'a', '--commit', c.git('rev-parse', 'HEAD'))


def test_a_sensitive_change_still_needs_ack(p):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    p.push_batch(B3, [('claim', 'run-3'), ('file', '.github/workflows/x.yml', 'on: push\n', 'a: implement ci'),
                      ('status', 'a', {}), ('done',)])
    assert p.collect() == 0
    with pytest.raises(SystemExit, match='ack-sensitive'):
        c.cli('verify', '--id', 'a', '--by', 'reader', '--verdict', 'pass', '--evidence', 'x')


# --- hook: running, stalled once, never failed ---------------------------------------------------------------------

def test_hook_reports_a_stalled_claim_once_and_never_fails_it(p, capsys):
    c = p.c
    c.configure(codex_cloud={'env': 'env-demo', 'stall_after': '1h'})
    p.queue('a')
    assert p.paste('a') == 0
    c.xq.append_many(c.repo, [dict(event='seen', id='a', cloud_claim='1' * 40, cloud_run_id='run-3',
                                   cloud_claim_at='2026-01-01T00:00:00Z')])
    capsys.readouterr()
    assert c.cli('hook') == 2
    err = capsys.readouterr().err
    assert 'stalled' in err and B3 in err and 'Cloud-Done' in err
    assert c.cli('hook') == 0
    assert 'stalled' not in capsys.readouterr().err
    assert c.state('a')['status'] == 'running'


def test_hook_stall_without_claim_counts_from_paste_and_skips_generic_stale(p, capsys):
    c = p.c
    c.configure(codex_cloud={'env': 'env-demo', 'stall_after': '2h'})
    old = '2026-01-01T00:00:00Z'
    c.xq.append_many(c.repo, [dict(event='assign', id='a', executor='codex-cloud', brief=str(c.brief), ts=old,
                                   pasted=True, pasted_at=old, branch=B2, queued=False)])
    assert c.cli('hook', '--stale-hours', '1') == 2
    err = capsys.readouterr().err
    assert 'stalled' in err and 'pasted at' in err and 'stale running' not in err
    assert c.cli('hook', '--stale-hours', '1') == 0


def test_hook_reports_a_run_once_even_after_its_claim_is_collected(p, capsys):
    c = p.c
    c.configure(codex_cloud={'env': 'env-demo', 'stall_after': '1h'})
    old = '2026-01-01T00:00:00Z'
    c.xq.append_many(c.repo, [dict(event='assign', id='a', executor='codex-cloud', brief=str(c.brief), ts=old,
                                   pasted=True, pasted_at=old, branch=B3, queued=False)])
    assert c.cli('hook') == 2
    assert 'stalled' in capsys.readouterr().err
    c.xq.append_many(c.repo, [dict(event='seen', id='a', cloud_claim='1' * 40, cloud_run_id='run-3',
                                   cloud_claim_at='2026-01-01T01:00:00Z')])
    assert c.cli('hook') == 0
    assert 'stalled' not in capsys.readouterr().err


def test_hook_does_not_report_a_fresh_pasted_run(p, capsys):
    c = p.c
    p.queue('a')
    assert p.paste('a') == 0
    assert c.cli('hook') == 0
    assert 'stalled' not in capsys.readouterr().err


@pytest.mark.parametrize('value', ['', 'soon', 5, '-1h'])
def test_invalid_stall_after_is_refused(p, value):
    p.c.configure(codex_cloud={'env': 'env-demo', 'stall_after': value})
    with pytest.raises(SystemExit, match='invalid .agents/config.json'):
        p.c.cli('status')
