"""Production evidence processing through the admitted pair entry; external IO only is fake."""
from types import SimpleNamespace

from test_orbita_pair_it import it_fixture, approve
from tools.orbita_pair_admission import launch_task as launch_pair
from tools.cycle_recovery import fingerprint
import json
import pytest


# Literal simulator/PostgreSQL measurements, independent of the evaluator.
SAMPLES = {
    'resource_windows': dict(assessment_at=90, resources_at=92, sent_at=100, max_age=15),
    'own_settlement_cash': dict(currency='RUB', own=100, borrowed=500, available=100),
    'fees_for_volume': dict(price=10, lots=2, lot_size=10, rate='0.003', fee='0.6'),
    'mandatory_reserve': dict(cash=100, reserve=20, available=80),
    'available_securities': dict(total=10, blocked=3, available=7),
    'incomplete_stale_no_send': dict(incomplete_posts=0, stale_posts=0),
    'no_fixture_tariff': dict(origin='fixture', real_tariff=None),
    'direction_instrument_lots_limit': dict(request={'direction':'BUY','instrument':'uid-1','lots':2,'limit':'10.5'},
                                           intent={'direction':'BUY','instrument':'uid-1','lots':2,'limit':'10.5'}),
    'price_step_boundary': dict(step='0.1', buy_input='10.59', buy_limit='10.5', sell_input='10.51', sell_limit='10.6'),
    'a191_buy_sell': dict(pair='CNY/RUB', position_source='GetPositions.money', currency_uid='cny-uid',
                          buy_uid='cny-uid', sell_uid='cny-uid', buy_posts=1, sell_posts=1),
    'follower_read_only': dict(reads=2, posts=0, cancels=0),
    'lost_post_one_send': dict(response_lost=True, post_count=1, restart_post_count=1),
    'saved_account_uuid_request': dict(saved_account='fixture-account', saved_uuid='11111111-1111-4111-8111-111111111111',
        queried_account='fixture-account', queried_uuid='11111111-1111-4111-8111-111111111111', order_id_type='ORDER_ID_TYPE_REQUEST'),
    'response_identity_stages': dict(account_mismatch_accepted=False, request_mismatch_accepted=False,
        instrument_mismatch_accepted=False, invalid_stage_accepted=False, matched_stage_accepted=True),
    'lots_stream_units': dict(stage_lots=2, lot_size=10, stream_units=20, compared_units=20),
    'partial_cancel_reject_unknown': dict(partial='partial', cancel='cancelled', reject='rejected', missing='unknown'),
}


def reports_for(result):
    return dict(schema=1, context=result['it']['context'],
        stage_report=fingerprint(result['it']['checks']['reports'][-1]),
        producer='orbita-simulator-postgres-v1', reports=[dict(observation=name,
            source='postgresql' if name == 'saved_account_uuid_request' else 'simulator',
            data=json.loads(json.dumps(data)), urls=['https://example.test/fixture/report']) for name, data in SAMPLES.items()], history={})


def checked_fixture(tmp_path, monkeypatch):
    packet, ports, remote, runners, state = evidence_fixture(tmp_path, monkeypatch)
    checked = launch_pair(packet, state, ports=ports)
    document = reports_for(checked)
    ports.evidence.read = lambda: document
    return packet, ports, remote, runners, state, document


def evidence_fixture(tmp_path, monkeypatch):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    ports.evidence = SimpleNamespace(read=lambda: None)
    state = tmp_path / 'entry.sqlite'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    return packet, ports, remote, runners, state


def test_green_it_without_observations_is_durable_partial(tmp_path, monkeypatch):
    packet, ports, remote, runners, state = evidence_fixture(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'partial', result
    assert len(result['evidence']['evidence']) == 3
    assert all(row['met'] is False for row in result['evidence']['evidence'].values())
    assert 'lost_post_one_send' in str(result['evidence'])
    assert result['closed_stages'] == ['publication', 'closeout', 'handoff']
    assert launch_pair(packet, state, ports=ports) == result
    assert len(runners) == 2 and remote.effects == ['claim']


def test_complete_measurements_require_bound_native_review(tmp_path, monkeypatch):
    packet, ports, remote, runners, state, document = checked_fixture(tmp_path, monkeypatch)
    # The external model sees the real serialized context; it cannot produce observations.
    ports.result_review = approved_review
    contexts = ports.review_contexts
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'evidence_ready', result
    assert all(row['met'] is True for row in result['evidence']['evidence'].values())
    assert result['review']['binding'] == fingerprint(result['evidence'])
    assert contexts[0]['receipt'] == result['evidence']
    assert contexts[0]['tree'] == result['candidate']['tree']
    assert contexts[0]['files']
    assert launch_pair(packet, state, ports=ports) == result
    assert len(contexts) == 1 and len(runners) == 2 and remote.effects == ['claim']


def approved_review(context):
    return dict(approved=True, binding=context['evidence_digest'], tree=context['tree'], findings=[])


@pytest.mark.parametrize('name', list(SAMPLES))
def test_each_observation_is_required_and_cannot_be_replaced_by_green(tmp_path, monkeypatch, name):
    packet, ports, remote, runners, state, document = checked_fixture(tmp_path, monkeypatch)
    report = next(r for r in document['reports'] if r['observation'] == name)
    report['data'] = dict(status='GREEN', tests=42, failures=0, model_approved=True)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'partial', result
    assert any(name in r['remainder'] for r in result['evidence']['evidence'].values())
    assert ports.review_contexts == []


@pytest.mark.parametrize('damage', ['tree', 'run', 'command', 'image', 'report', 'producer', 'duplicate'])
def test_foreign_reports_stop_without_review(tmp_path, monkeypatch, damage):
    packet, ports, _, runners, state, document = checked_fixture(tmp_path, monkeypatch)
    if damage == 'tree':
        document['context']['tree'] = 'f' * 40
    elif damage == 'run':
        document['context']['claim']['run_id'] = 'f' * 32
    elif damage == 'command':
        document['context']['checks'][0]['argv'].append('foreign')
    elif damage == 'image':
        document['context']['runner_image'] = 'sha256:' + 'f' * 64
    elif damage == 'report':
        document['stage_report'] = 'f' * 64
    elif damage == 'producer':
        document['producer'] = 'model'
    else:
        document['reports'].append(document['reports'][0])
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert ports.review_contexts == [] and len(runners) == 2


def history_for(packet, ports, document):
    from hashlib import sha256
    files = ports.candidate['baseline'] | {packet['tasks'][0]['profile']['writable_files'][0]: b'class Changed {}\n'}
    groups = dict(code={}, dependencies={}, tests={})
    for path, data in files.items():
        kind = 'dependencies' if path.endswith('pom.xml') else 'tests' if '/test/' in path else 'code'
        groups[kind][path] = sha256(data).hexdigest()
    return dict(repository=packet['repository'], issue=20, criterion='20.2', observation='a191_buy_sell',
        tree=document['context']['tree'], status='passed', scope='synthetic',
        urls=['https://example.test/fixture/a191'], coverage_complete=True, inputs=groups)


def test_history_cannot_claim_complete_coverage_with_an_omitted_input(tmp_path, monkeypatch):
    packet, ports, _, _, state, document = checked_fixture(tmp_path, monkeypatch)
    history = history_for(packet, ports, document)
    document['history']['a191_buy_sell'] = history
    document['reports'] = [r for r in document['reports'] if r['observation'] != 'a191_buy_sell']
    path = next(iter(history['inputs']['tests']))
    del history['inputs']['tests'][path]
    ports.result_review = approved_review
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'partial', result
    row = next(r for r in result['evidence']['evidence'].values() if 'a191_buy_sell' in r['history'])
    assert row['history']['a191_buy_sell']['applicability'] == 'unknown'
    assert row['accepted'] and 'a191_buy_sell' in row['remainder']


@pytest.mark.parametrize('damage', ['binding', 'tree', 'findings', 'unknown', 'lost'])
def test_bad_review_preserves_evidence_and_stops_without_retry(tmp_path, monkeypatch, damage):
    packet, ports, remote, runners, state, document = checked_fixture(tmp_path, monkeypatch)
    def reviewer(context):
        if damage == 'lost':
            raise OSError('SECRET lost response')
        answer = approved_review(context)
        if damage == 'binding':
            answer['binding'] = 'f' * 64
        elif damage == 'tree':
            answer['tree'] = 'f' * 40
        elif damage == 'findings':
            answer['findings'] = ['insufficient coverage']
        else:
            return {'status': 'unknown'}
        return answer
    ports.result_review = reviewer
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert result['reason'] == 'queue_result_review_unconfirmed'
    assert all(r['met'] for r in result['evidence']['evidence'].values())
    assert 'SECRET' not in json.dumps(result)
    ports.result_review = approved_review
    assert launch_pair(packet, state, ports=ports) == result
    assert len(ports.review_contexts) == 1 and len(runners) == 2 and remote.effects == ['claim']


@pytest.mark.parametrize('change', [None, 'code', 'dependencies', 'tests', 'current-fail'])
def test_history_is_reused_only_for_complete_unchanged_inputs(tmp_path, monkeypatch, change):
    packet, ports, _, _, state, document = checked_fixture(tmp_path, monkeypatch)
    history = history_for(packet, ports, document)
    document['history']['a191_buy_sell'] = history
    if change == 'current-fail':
        next(r for r in document['reports'] if r['observation'] == 'a191_buy_sell')['data']['sell_posts'] = 0
    else:
        document['reports'] = [r for r in document['reports'] if r['observation'] != 'a191_buy_sell']
    if change in ('code', 'dependencies', 'tests'):
        path = next(iter(history['inputs'][change]))
        history['inputs'][change][path] = 'f' * 64
    ports.result_review = approved_review
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == ('evidence_ready' if change is None else 'partial'), result
    row = next(r for r in result['evidence']['evidence'].values() if 'a191_buy_sell' in r['history'])
    assert row['accepted'] and row['history']['a191_buy_sell']['source'] == history
    assert row['history']['a191_buy_sell']['applicability'] == (
        'changed' if change in ('code', 'dependencies', 'tests') else 'applicable')


@pytest.mark.parametrize('name, field, value', [
    ('resource_windows', 'assessment_at', 1), ('own_settlement_cash', 'available', 600),
    ('fees_for_volume', 'fee', '0.06'), ('mandatory_reserve', 'available', 100),
    ('available_securities', 'available', 10), ('incomplete_stale_no_send', 'stale_posts', 1),
    ('no_fixture_tariff', 'real_tariff', '0.003'), ('direction_instrument_lots_limit', 'request', {}),
    ('price_step_boundary', 'sell_limit', '10.5'), ('a191_buy_sell', 'sell_uid', 'other'),
    ('follower_read_only', 'posts', 1), ('lost_post_one_send', 'restart_post_count', 2),
    ('saved_account_uuid_request', 'order_id_type', 'ORDER_ID_TYPE_EXCHANGE'),
    ('response_identity_stages', 'invalid_stage_accepted', True),
    ('lots_stream_units', 'compared_units', 2), ('partial_cancel_reject_unknown', 'missing', 'filled'),
    ('lost_post_one_send', 'post_count', True), ('resource_windows', 'max_age', float('inf')),
])
def test_contradictory_measurements_never_become_pass(tmp_path, monkeypatch, name, field, value):
    packet, ports, _, _, state, document = checked_fixture(tmp_path, monkeypatch)
    next(r for r in document['reports'] if r['observation'] == name)['data'][field] = value
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'partial', result
    assert result['evidence']['observations'][name]['status'] == 'failed'
    assert ports.review_contexts == []


@pytest.mark.parametrize('field, actual, malformed', [('lots', 1, True), ('lots', 2, 2.0),
                                                    ('limit', 1, True), ('limit', 10, 10.0)])
def test_intent_types_are_validated_independently_of_equal_request(tmp_path, monkeypatch, field, actual, malformed):
    packet, ports, _, _, state, document = checked_fixture(tmp_path, monkeypatch)
    data = next(r for r in document['reports'] if r['observation'] == 'direction_instrument_lots_limit')['data']
    data['request'][field], data['intent'][field] = actual, malformed
    ports.result_review = approved_review
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'partial', result
    assert result['evidence']['observations']['direction_instrument_lots_limit']['status'] == 'failed'


def review_process(root, action):
    import os
    import tempfile
    from pathlib import Path
    from tools import orbita_operator
    import contextlib
    import io
    with tempfile.TemporaryDirectory(dir=root) as temporary, pytest.MonkeyPatch.context() as patch:
        packet, ports, remote, runners, records = it_fixture(Path(temporary), patch)
        ports.evidence = SimpleNamespace(read=lambda: None)
        state = root / 'entry.sqlite'
        previous = root / 'public-result.json'
        if action == 'prepare':
            waiting = launch_pair(packet, state, ports=ports)
            approve(packet, waiting['it'], records)
            result = launch_pair(packet, state, ports=ports)
            previous.write_text(json.dumps(result))
            (root / 'reports.json').write_text(json.dumps(reports_for(result)))
            (root / 'remote.json').write_text(json.dumps(dict(comments=remote.comments, effects=remote.effects)))
        else:
            result = json.loads(previous.read_text())
            saved = json.loads((root / 'remote.json').read_text())
            remote.comments, remote.effects = saved['comments'], saved['effects']
            approve(packet, result['it'], records)
            ports.evidence.read = lambda: json.loads((root / 'reports.json').read_text())
            if action == 'correct':
                ports.candidate['corrections'] = [dict(tree=result['candidate']['tree'], feedback='New correction')]
                ports.replacement = 'class Corrected {}\n'
            def reviewer(context):
                if action == 'crash':
                    os._exit(24)
                return approved_review(context)
            ports.result_review = reviewer
            packet_file = root / 'packet.json'
            packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file), '--state', str(state)],
                                    pair_ports=ports)
            result = json.loads(output.getvalue())
        print(json.dumps(dict(result=result, model_calls=len(ports.http_calls), runners=len(runners), effects=remote.effects)))


def test_process_loss_in_review_stops_before_correction_or_model_retry(tmp_path):
    import subprocess
    import sys
    command = [sys.executable, '-B', '-c',
        'from test_orbita_pair_evidence import review_process; from pathlib import Path; import sys; '
        'review_process(Path(sys.argv[1]), sys.argv[2])', str(tmp_path)]
    def invoke(action):
        return subprocess.run(command + [action], capture_output=True, text=True, timeout=60)
    first = invoke('prepare')
    assert first.returncode == 0, first.stderr
    assert invoke('crash').returncode == 24
    resumed = invoke('correct')
    assert resumed.returncode == 0, resumed.stderr
    result = json.loads(resumed.stdout)
    assert result['result']['status'] == 'stopped'
    assert result['result']['reason'] == 'queue_result_review_unconfirmed'
    assert result['result']['evidence']['evidence']
    assert result['model_calls'] == result['runners'] == 0
    assert result['effects'] == ['claim']
