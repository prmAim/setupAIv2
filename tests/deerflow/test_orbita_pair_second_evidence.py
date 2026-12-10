"""Second-task reports through the production entry, with a controlled predecessor."""
from types import SimpleNamespace

from test_orbita_pair_it import it_fixture, approve
from test_orbita_pair_evidence import approved_review
from tools.cycle_recovery import Recovery, fingerprint
from tools.orbita_pair_admission import launch_pair
from tools.orbita_queue_window import QueueWindow
from tools.orbita_queue_evidence import matrix
from tools.project_gate import tree_id
import json
import pytest


SAMPLES = {
    'intent_reserve_before_send': ('postgresql', dict(intent_seq=1, reserve_seq=2, sending_seq=3, commit_seq=4, post_seq=5)),
    'unknown_send_commit_reconcile': ('postgresql', dict(send_response_lost=True, commit_response_lost=True,
        reconcile_seq=8, next_action_seq=9, durable_posts=1, observed_posts=1, restart_posts=1, state='partial')),
    'stream_snapshot_both_orders': ('postgresql', dict(stream_first=dict(posts=1, trades=2, position=20, reserve=30),
        snapshot_first=dict(posts=1, trades=2, position=20, reserve=30), filled_units=20, remaining_reserve=30)),
    'independent_send_trade_position_reserve': ('postgresql', dict(simulator_posts=1, db_posts=1,
        simulator_trades=2, db_trades=2, initial_position=10, filled_units=20, position=30,
        initial_reserve=50, consumed_reserve=20, reserve=30)),
    'original_active_deadline': ('simulator', dict(original_deadline=100, restart_at=90, restored_deadline=100, cancel_at=100)),
    'fill_during_cancel': ('postgresql', dict(cancel_seq=10, fill_seq=11, cancelled_seq=12,
        before_units=10, fill_units=5, final_units=15, released_reserve=35, reserve_before=40, consumed_reserve=5)),
    'resource_opposing_contention': ('simulator', dict(available=100, granted_reserves=[70, 30],
        competing_requests=3, accepted_requests=2, opposing_while_active_posts=0)),
    'a222_instrument_wait': ('simulator', dict(wait_instrument='uid-a', blocked_instrument='uid-a',
        other_instrument='uid-b', blocked_posts=0, other_posts=1)),
    'proven_order_continue': ('simulator', dict(proof_seq=4, resume_seq=5, expected_units=75, observed_units=75, posts=1)),
    '75_72_pause': ('simulator', dict(expected_units=75, observed_units=72, paused=True, posts=0)),
    'missed_0200_single_recalculation': ('postgresql', dict(due_deadlines=[100, 200, 300],
        recalculations=1, completed_deadline=300, restart_recalculations=1, schedule='02:00 Europe/Moscow')),
    'atomic_mode_completed_deadline': ('postgresql', dict(mode_tx='tx1', deadline_tx='tx1',
        recalculation_tx='tx1', mode='active', completed_deadline=300, latest_due=300)),
    'before_after_commit': ('postgresql', dict(before=dict(mode='waiting', completed_deadline=100, recalculations=0),
        after=dict(mode='active', completed_deadline=300, recalculations=1), latest_due=300)),
    'lost_commit_response': ('postgresql', dict(response_lost=True, reconcile_seq=5, action_seq=6,
        durable_recalculations=1, restart_recalculations=1, durable_deadline=300, restored_deadline=300)),
    'manual_stop_restart': ('postgresql', dict(before_mode='stopped', first_restart_mode='stopped',
        second_restart_mode='stopped', first_recalculations=1, second_recalculations=1, posts=0, cancels=0)),
    'db_failure_no_send_cancel': ('simulator', dict(db_available=False, attempted_posts=1,
        attempted_cancels=1, posts=0, cancels=0)),
}


def checked_second(tmp_path, monkeypatch):
    packet, ports, remote, runners, records, state = second_fixture(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    assert waiting['status'] == 'waiting_it', waiting
    approve(packet, waiting['it'], records)
    checked = launch_pair(packet, state, ports=ports)
    assert checked['status'] == 'partial', checked
    document = dict(schema=1, context=checked['it']['context'],
        stage_report=fingerprint(checked['it']['checks']['reports'][-1]),
        producer='orbita-simulator-postgres-v1', history={}, reports=[dict(observation=name,
            source=source, data=json.loads(json.dumps(data)), urls=['https://example.test/issue21/report'])
            for name, (source, data) in SAMPLES.items()])
    ports.evidence.read = lambda: document
    return packet, ports, remote, runners, state, document


def second_fixture(tmp_path, monkeypatch, *, state=None):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    state = state or tmp_path / 'entry.sqlite'
    recovery = Recovery(state)
    first, second = packet['tasks']
    QueueWindow(recovery, packet, first['run'], repository=packet['repository']).start()
    task = dict(repository=packet['repository'], issue_number=21, run_id=second['run'], ready=True)
    sha = 'e' * 40
    ports.candidate['baseline'] = ports.candidate['baseline'] | {
        first['profile']['writable_files'][0]: b'class Predecessor {}\n'}
    predecessor_tree = tree_id(ports.candidate['baseline'], ports.candidate['modes'])
    # This slice consumes an already confirmed predecessor, not a second handoff implementation.
    previous = dict(binding=dict(expected=dict(repository=packet['repository'], issue_number=20,
        base='main', tree=predecessor_tree)), merge='merged', merge_commit=sha,
        next_action='dispatched', task=task,
        main_ci=dict(status='success', runs=[dict(head_sha=sha, event='push', head_branch='main',
            status='completed', conclusion='success')]),
        closeout=dict(complete=True, receipts=dict(criteria={}, comment={}, close={}),
            readback=dict(repository=packet['repository'], issue_number=20, main_sha=sha,
                state='closed', state_reason='completed')))
    recovery.progress(first['run'], previous)
    recovery.next_task(first['run'], packet['repository'], [task], merged=True)
    remote.issue['issue_number'] = 21
    original = ports.github
    def github(args):
        path = args[-1]
        if path.endswith('/commits/main'):
            return dict(sha=sha, commit=dict(tree=dict(sha=predecessor_tree)))
        if '/issues/20' in path:
            return dict(number=20, node_id='issue-20', state='closed', state_reason='completed', body='')
        if '/issues/21' in path or args[0] == 'graphql' or '/issues?' in path:
            return remote.github(args)
        if path.endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=sha))
        if path.endswith('/git/commits/' + sha):
            return dict(sha=sha, tree=dict(sha=predecessor_tree))
        return original(args)
    ports.github = github
    ports.candidate['goal'].update(issue_number=21, revision=sha,
                                  criteria=[row['criterion'] for row in matrix(21)])
    # Reuse the HTTP fixture's no-change write; scope stays owned by the real candidate.
    ports.candidate_path = second['profile']['writable_files'][0]
    ports.evidence = SimpleNamespace(read=lambda: None)
    ports.result_review = approved_review
    return packet, ports, remote, runners, records, state


def test_second_entry_uses_confirmed_base_and_own_evidence_matrix(tmp_path, monkeypatch):
    packet, ports, remote, runners, records, state = second_fixture(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    assert waiting['status'] == 'waiting_it', waiting
    assert waiting['candidate']['claim']['number'] == 21
    assert waiting['it']['context']['base_revision'] == 'e' * 40
    approve(packet, waiting['it'], records)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'partial', result
    assert [row['id'] for row in result['evidence']['matrix']] == ['21.1', '21.2', '21.3']
    assert result['evidence']['binding']['issue'] == 21
    assert result['evidence']['binding']['run'] == packet['tasks'][1]['run']
    assert remote.effects == ['claim'] and len(runners) == 2
    assert launch_pair(packet, state, ports=ports) == result


def test_journal_measurements_prove_first_criterion(tmp_path, monkeypatch):
    packet, ports, remote, _, state, document = checked_second(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    row = result['evidence']['evidence'][matrix(21)[0]['criterion']]
    assert row['met'] is True, row
    assert remote.effects == ['claim']


def test_active_order_measurements_prove_second_criterion(tmp_path, monkeypatch):
    packet, ports, remote, _, state, _ = checked_second(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    row = result['evidence']['evidence'][matrix(21)[1]['criterion']]
    assert row['met'] is True, row
    assert remote.effects == ['claim']


def test_complete_second_report_has_own_review_and_no_closeout(tmp_path, monkeypatch):
    packet, ports, remote, runners, state, _ = checked_second(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'evidence_ready', result
    assert all(row['met'] for row in result['evidence']['evidence'].values())
    assert result['review']['binding'] == fingerprint(result['evidence'])
    assert ports.review_contexts[0]['receipt'] == result['evidence']
    assert result['closed_stages'] == ['publication', 'closeout', 'handoff']
    assert launch_pair(packet, state, ports=ports) == result
    assert len(ports.review_contexts) == 1 and len(runners) == 2 and remote.effects == ['claim']


def test_default_cli_accepts_only_confirmed_second_inputs(tmp_path, monkeypatch):
    import base64
    import contextlib
    import io
    from tools import orbita_pair_runtime as runtime, orbita_operator
    packet, ports, remote, runners, records, state = second_fixture(tmp_path, monkeypatch)
    root = tmp_path / 'operator'
    root.mkdir(mode=0o700)
    def write(name, value):
        path = root / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)
    for name, value in {
        'approval.json': ports.permission(), 'runtime.json': ports.identity(),
        'candidate.json': dict(packet=fingerprint(packet), goal=ports.candidate['goal'],
                               parent_date=ports.candidate['parent_date'], corrections=[]),
        'base.json': dict(files={p: base64.b64encode(b).decode() for p, b in ports.candidate['baseline'].items()},
                          modes=ports.candidate['modes']),
    }.items():
        write(name, value)
    for name, value in [('issue.md', ''), ('github-token', 'fixture-token')]:
        (root / name).write_text(value)
        (root / name).chmod(0o600)
    monkeypatch.setattr(runtime, 'ROOT', root)
    monkeypatch.setattr(runtime, 'TOKEN_PATH', root / 'github-token')
    monkeypatch.setenv('SETUPAIV2_QUEUE_OPERATOR_COMMIT', packet['operator_commit'])
    monkeypatch.setenv('SETUPAIV2_QUEUE_RUNTIME_IMAGE', packet['runtime_image'])
    def request(secret, method, path, payload=None):
        assert secret == 'fixture-token'
        if path == 'user':
            return dict(id=packet['owner'], type='User')
        if path == 'graphql':
            return ports.github(['graphql', 'number=' + str(payload['variables']['number'])])[0]
        if method == 'POST':
            assert path == 'repos/prmAim/orbita/issues/21/comments'
            return ports.post(packet['repository'], 21, payload['body'])
        if '&page=' in path:
            return ports.github(['--method', 'GET', '--paginate', '--slurp', path.split('&page=')[0]])[0]
        return ports.github(['--method', 'GET', path])
    monkeypatch.setattr('tools.cycle_closeout_https._request', request)
    monkeypatch.setattr('tools.verify_orbita_postgres.run_reviewed', ports.it.runner)
    packet_file = tmp_path / 'packet.json'
    packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    def invoke():
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file), '--state', str(state)])
        return code, json.loads(output.getvalue())
    code, waiting = invoke()
    assert code == 0 and waiting['status'] == 'waiting_it', waiting
    approve(packet, waiting['it'], records)
    write('it-grant.json', records['grant'])
    write('it-review.json', records['review'])
    _, checked = invoke()
    assert checked['status'] == 'partial', checked
    write('evidence.json', dict(schema=1, context=checked['it']['context'],
        stage_report=fingerprint(checked['it']['checks']['reports'][-1]),
        producer='orbita-simulator-postgres-v1', history={}, reports=[dict(observation=name,
            source=source, data=data, urls=['https://example.test/issue21/report'])
            for name, (source, data) in SAMPLES.items()]))
    code, result = invoke()
    assert code == 0 and result['status'] == 'evidence_ready', result
    assert result['evidence']['binding']['issue'] == 21
    assert invoke() == (code, result)
    assert remote.effects == ['claim'] and len(runners) == 2 and len(ports.review_contexts) == 1


def test_every_observation_and_field_is_required(tmp_path, monkeypatch):
    packet, ports, remote, _, state, document = checked_second(tmp_path, monkeypatch)
    reports = document['reports']
    for report in list(reports):
        name = report['observation']
        reports.remove(report)
        result = launch_pair(packet, state, ports=ports)
        assert result['status'] == 'partial', name
        assert any(name in row['remainder'] for row in result['evidence']['evidence'].values())
        reports.append(report)
        data = report['data']
        for field in list(data):
            value = data.pop(field)
            result = launch_pair(packet, state, ports=ports)
            assert result['status'] == 'partial', (name, field)
            assert result['evidence']['observations'][name]['status'] == 'failed'
            data[field] = value
        report['source'] = 'model'
        assert launch_pair(packet, state, ports=ports)['status'] == 'partial'
        report['source'] = SAMPLES[name][0]
    assert ports.review_contexts == [] and remote.effects == ['claim']


CONTRADICTIONS = [
    ('intent_reserve_before_send', 'post_seq', 4),
    ('unknown_send_commit_reconcile', 'restart_posts', 2),
    ('stream_snapshot_both_orders', 'snapshot_first', dict(posts=2, trades=2, position=20, reserve=30)),
    ('independent_send_trade_position_reserve', 'position', 31),
    ('original_active_deadline', 'restored_deadline', 101),
    ('fill_during_cancel', 'released_reserve', 40),
    ('resource_opposing_contention', 'granted_reserves', [70, 40]),
    ('a222_instrument_wait', 'other_instrument', 'uid-a'),
    ('proven_order_continue', 'observed_units', 72),
    ('75_72_pause', 'paused', False),
    ('missed_0200_single_recalculation', 'restart_recalculations', 2),
    ('atomic_mode_completed_deadline', 'deadline_tx', 'tx2'),
    ('before_after_commit', 'before', dict(mode='active', completed_deadline=300, recalculations=1)),
    ('lost_commit_response', 'action_seq', 4),
    ('manual_stop_restart', 'second_restart_mode', 'active'),
    ('db_failure_no_send_cancel', 'cancels', 1),
    ('unknown_send_commit_reconcile', 'durable_posts', True),
    ('proven_order_continue', 'posts', 1.0),
]


def test_contradictions_do_not_become_pass(tmp_path, monkeypatch):
    packet, ports, remote, _, state, document = checked_second(tmp_path, monkeypatch)
    for name, field, value in CONTRADICTIONS:
        report = next(row for row in document['reports'] if row['observation'] == name)
        original = report['data'][field]
        report['data'][field] = value
        result = launch_pair(packet, state, ports=ports)
        assert result['status'] == 'partial', (name, field, result)
        report['data'][field] = original
    assert ports.review_contexts == [] and remote.effects == ['claim']


@pytest.mark.parametrize('damage', ['issue', 'claim', 'run', 'tree', 'base', 'report', 'foreign-observation'])
def test_second_rejects_foreign_reports(tmp_path, monkeypatch, damage):
    packet, ports, remote, _, state, document = checked_second(tmp_path, monkeypatch)
    if damage in ('issue', 'claim', 'run'):
        key = dict(issue='number', claim='claim_id', run='run_id')[damage]
        document['context']['claim'][key] = 20 if damage == 'issue' else 'foreign'
    elif damage in ('tree', 'base'):
        document['context']['tree' if damage == 'tree' else 'base_revision'] = packet['initial_revision']
    elif damage == 'report':
        document['stage_report'] = 'f' * 64
    else:
        document['reports'][0]['observation'] = 'a191_buy_sell'
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert ports.review_contexts == [] and remote.effects == ['claim']


def test_second_history_keeps_acceptance_but_requires_current_applicability(tmp_path, monkeypatch):
    from hashlib import sha256
    packet, ports, remote, _, state, document = checked_second(tmp_path, monkeypatch)
    name = 'stream_snapshot_both_orders'
    groups = dict(code={}, dependencies={}, tests={})
    for path, data in ports.candidate['baseline'].items():
        group = 'dependencies' if path.endswith('pom.xml') else 'tests' if '/test/' in path else 'code'
        groups[group][path] = sha256(data).hexdigest()
    history = dict(repository=packet['repository'], issue=21, criterion='21.1', observation=name,
        tree=packet['initial_tree'], status='passed', scope='synthetic',
        urls=['https://example.test/accepted-partial'], coverage_complete=True, inputs=groups)
    report = next(r for r in document['reports'] if r['observation'] == name)
    document['reports'].remove(report)
    for damage in ('missing-path', 'code', 'dependencies', 'tests', 'current-fail', None):
        old = json.loads(json.dumps(history))
        if damage == 'missing-path':
            old['inputs']['tests'].pop(next(iter(old['inputs']['tests'])))
        elif damage in groups:
            old['inputs'][damage][next(iter(old['inputs'][damage]))] = 'f' * 64
        elif damage == 'current-fail':
            document['reports'].append(report | dict(data={}))
        document['history'][name] = old
        result = launch_pair(packet, state, ports=ports)
        assert result['status'] == ('evidence_ready' if damage is None else 'partial'), (damage, result)
        row = result['evidence']['evidence'][matrix(21)[0]['criterion']]
        assert row['accepted'] and row['history'][name]['source'] == old
        assert row['history'][name]['applicability'] == ('unknown' if damage == 'missing-path' else
            'changed' if damage in groups else 'applicable')
        if damage == 'current-fail':
            document['reports'].pop()
    assert len(ports.review_contexts) == 1 and remote.effects == ['claim']


@pytest.mark.parametrize('damage', ['binding', 'tree', 'lost'])
def test_second_requires_own_durable_review(tmp_path, monkeypatch, damage):
    packet, ports, remote, runners, state, _ = checked_second(tmp_path, monkeypatch)
    def reviewer(context):
        if damage == 'lost':
            raise OSError('SECRET lost response')
        return approved_review(context) | {damage: 'f' * (64 if damage == 'binding' else 40)}
    ports.result_review = reviewer
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped' and result['reason'] == 'queue_result_review_unconfirmed'
    ports.result_review = approved_review
    assert launch_pair(packet, state, ports=ports) == result
    assert 'SECRET' not in json.dumps(result)
    assert len(ports.review_contexts) == 1 and len(runners) == 2 and remote.effects == ['claim']


@pytest.mark.parametrize('damage', ['closeout', 'ci', 'handoff', 'old-base', 'old-tree'])
def test_second_refuses_unconfirmed_predecessor_before_effects(tmp_path, monkeypatch, damage):
    packet, ports, remote, runners, _, state = second_fixture(tmp_path, monkeypatch)
    recovery = Recovery(state)
    previous = recovery.progress(packet['tasks'][0]['run'])
    if damage == 'closeout':
        previous['closeout']['complete'] = False
    elif damage == 'ci':
        previous['main_ci']['runs'][0]['head_sha'] = packet['initial_revision']
    elif damage == 'handoff':
        previous['task']['run_id'] = 'f' * 32
    elif damage == 'old-base':
        ports.candidate['goal']['revision'] = packet['initial_revision']
    else:
        ports.candidate['baseline'][packet['tasks'][0]['profile']['writable_files'][0]] = b'class Fixture {}\n'
    recovery.progress(packet['tasks'][0]['run'], previous)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert remote.effects == ports.http_calls == runners == []


def second_process(root, action):
    import os
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(dir=root) as work, pytest.MonkeyPatch.context() as patch:
        packet, ports, remote, runners, records, state = second_fixture(Path(work), patch,
                                                                       state=root / 'entry.sqlite')
        if action == 'prepare':
            waiting = launch_pair(packet, state, ports=ports)
            approve(packet, waiting['it'], records)
            result = launch_pair(packet, state, ports=ports)
            document = dict(schema=1, context=result['it']['context'],
                stage_report=fingerprint(result['it']['checks']['reports'][-1]),
                producer='orbita-simulator-postgres-v1', history={}, reports=[dict(observation=name,
                    source=source, data=data, urls=['https://example.test/issue21/report'])
                    for name, (source, data) in SAMPLES.items()])
            (root / 'reports.json').write_text(json.dumps(document))
            (root / 'remote.json').write_text(json.dumps(dict(comments=remote.comments, effects=remote.effects)))
        else:
            document = json.loads((root / 'reports.json').read_text())
            saved = json.loads((root / 'remote.json').read_text())
            remote.comments, remote.effects = saved['comments'], saved['effects']
            approve(packet, dict(context=document['context'], binding=fingerprint(document['context'])), records)
            ports.evidence.read = lambda: document
            def reviewer(context):
                if action == 'crash':
                    os._exit(24)
                return approved_review(context)
            ports.result_review = reviewer
            if action == 'resume':
                ports.candidate['corrections'] = [dict(tree=document['context']['tree'], feedback='Correction')]
            result = launch_pair(packet, state, ports=ports)
        print(json.dumps(dict(result=result, model_calls=len(ports.http_calls), runners=len(runners), effects=remote.effects)))


def test_second_process_loss_does_not_repeat_review_or_execute_correction(tmp_path):
    import subprocess
    import sys
    command = [sys.executable, '-B', '-c',
        'from test_orbita_pair_second_evidence import second_process; from pathlib import Path; import sys; '
        'second_process(Path(sys.argv[1]), sys.argv[2])', str(tmp_path)]
    def invoke(action):
        return subprocess.run(command + [action], capture_output=True, text=True, timeout=60)
    prepared = invoke('prepare')
    assert prepared.returncode == 0, prepared.stderr
    assert invoke('crash').returncode == 24
    resumed = invoke('resume')
    assert resumed.returncode == 0, resumed.stderr
    result = json.loads(resumed.stdout)
    assert result['result']['status'] == 'stopped'
    assert result['result']['reason'] == 'queue_result_review_unconfirmed'
    assert result['result']['evidence']['binding']['issue'] == 21
    assert result['model_calls'] == result['runners'] == 0 and result['effects'] == ['claim']
