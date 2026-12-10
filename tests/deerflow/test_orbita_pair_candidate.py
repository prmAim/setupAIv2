"""Pair entry with real native roles and synthetic external services only."""
from types import SimpleNamespace
from pathlib import Path
import pytest
import json
import httpx

from test_orbita_queue_candidate import candidate_fixture
from tools.cycle_recovery import fingerprint
from tools import orbita_operator_packet as packets
from tools.orbita_pair_admission import launch_task as launch_pair, read_sources


def pair_fixture(tmp_path, monkeypatch):
    cycle, old, observed, runners, remote, edited = candidate_fixture(
        tmp_path, monkeypatch, grant_candidate=None)
    original = cycle.github

    def github(args):
        path = args[-1]
        if path.endswith('/commits/main'):
            return dict(sha=old['initial_revision'], commit=dict(tree=dict(sha=old['initial_tree'])))
        if '/issues/21' in path:
            value = original([*args[:-1], path.replace('/issues/21', '/issues/20')])
            if isinstance(value, dict):
                value = value | dict(number=21, node_id='issue-21')
            return value
        return original(args)

    packet = packets.pair_packet_for(old, source_digest=fingerprint(read_sources(old, github)),
                                    body_hashes=[t['body_sha256'] for t in old['tasks']])
    from tools import orbita_pilot_worker as clock
    monkeypatch.setattr(clock, '_now', lambda: 100)
    monkeypatch.setattr(clock, '_clock_id', lambda: 'pair-test')
    grant = dict(schema=1, authorized=True, owner=packet['owner'], packet=fingerprint(packet),
                 clock='pair-test', starts_at=100, expires_at=10900, revoked=False)
    ports = SimpleNamespace(github=github, post=remote.post, permission=lambda: grant,
        identity=lambda: {k: packet[k] for k in ('operator_commit', 'runtime_image', 'skills_bundle',
                                               'runner_image', 'engine_image', 'engine_images')},
        candidate=dict(baseline=cycle.project.baseline, modes=cycle.project.file_modes,
                       goal=cycle.project.target, issue_body='', bundle=Path('/bundle'),
                       parent_date='2026-12-07T00:00:00Z'))
    # Keep the real factory, provider, request serialization and native role.
    # Only HTTP is replaced, with private synthetic credentials.
    from deerflow.models.factory import create_chat_model
    from test_managed_codex import write_auth, event
    monkeypatch.setattr('deerflow.subagents.executor.create_chat_model', create_chat_model)
    home = tmp_path / 'auth'
    write_auth(home)
    monkeypatch.setenv('CODEX_HOME', str(home))
    client = httpx.AsyncClient
    ports.http_calls = []
    ports.fail_model = False
    ports.mixed_write = False
    ports.on_response = lambda: None
    ports.plan_text = None
    ports.replacement = None
    ports.clients = []
    ports.result_review = None
    ports.review_contexts = []
    observed.clear()
    path = packet['tasks'][0]['profile']['writable_files'][0]
    dependency = next(p for p in edited if p not in packet['tasks'][0]['profile']['writable_files'])

    def respond(request):
        ports.http_calls.append(str(request.url))
        assert str(request.url) == 'https://chatgpt.com/backend-api/codex/responses'
        assert request.method == 'POST'
        payload = json.loads(request.content)
        assert 'fixture-refresh' not in request.content.decode()
        if ports.fail_model:
            raise httpx.ReadError('SECRET fixture lost response')
        outputs = [r for r in payload['input'] if r.get('type') == 'function_call_output']
        if '"phase":"review-published"' in str(payload):
            text = next(r['content'] for r in payload['input']
                        if r.get('role') == 'user' and '/code-review {' in r['content'])
            context, _ = json.JSONDecoder().raw_decode(text.split('/code-review ', 1)[1])
            answer = ports.published_review(context)
        elif '"phase":"review-result"' in str(payload):
            text = next(r['content'] for r in payload['input']
                        if r.get('role') == 'user' and '/code-review {' in r['content'])
            context, _ = json.JSONDecoder().raw_decode(text.split('/code-review ', 1)[1])
            ports.review_contexts.append(context)
            answer = ports.result_review(context)
        elif '"phase":"plan"' in str(payload):
            text = next(r['content'] for r in payload['input']
                        if r.get('role') == 'user' and '/tdd {' in r['content'])
            context, _ = json.JSONDecoder().raw_decode(text.split('/tdd ', 1)[1])
            answer = dict(plan={c: ['targeted'] for c in context['criteria']})
        elif not outputs:
            answer = None
            output = [dict(type='function_call', name='read_candidate', call_id='read',
                           arguments=json.dumps(dict(paths=[dependency])))]
        elif outputs[-1]['call_id'] == 'read':
            observed.append(json.loads(outputs[-1]['output']))
            target = getattr(ports, 'candidate_path', observed[-1]['writable_files'][0])
            replacement = getattr(ports, 'replacements', {}).get(
                observed[-1]['requirements']['issue_number'], ports.replacement)
            edits = {target: replacement or edited[target].decode()}
            if ports.mixed_write:
                edits[dependency] = 'Forbidden'
            answer = None
            output = [dict(type='function_call', name='write_candidate', call_id='write',
                           arguments=json.dumps(dict(edits=edits)))]
        else:
            answer = dict(status='prepared')
        if answer is not None:
            text = ports.plan_text if '"phase":"plan"' in str(payload) and ports.plan_text is not None else json.dumps(answer)
            output = [dict(type='message', content=[dict(type='output_text', text=text)])]
        ports.on_response()
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              text='data: ' + json.dumps(event(output)) + '\n\n')

    class SyntheticClient(client):
        def __init__(self, **kw):
            ports.clients.append(kw)
            super().__init__(transport=httpx.MockTransport(respond), **kw)
    monkeypatch.setattr(httpx, 'AsyncClient', SyntheticClient)
    return packet, ports, remote, observed, runners, edited


def test_entry_prepares_claim_bound_candidate_before_any_it(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, edited = pair_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'candidate_prepared', result
    assert result['candidate']['tree'] != packet['initial_tree']
    assert result['candidate']['claim']['number'] == 20
    assert result['candidate']['changed_paths'] == [packet['tasks'][0]['profile']['writable_files'][0]]
    assert remote.effects == ['claim'] and runners == []
    assert len(ports.http_calls) == 4
    assert all(c.get('trust_env') is False and c.get('follow_redirects') is False for c in ports.clients)
    assert observed
    assert launch_pair(packet, state, ports=ports) == result
    assert remote.effects == ['claim'] and runners == []


def test_three_implementations_survive_reassembly_and_fourth_is_refused(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    result = launch_pair(packet, state, ports=ports)
    for index in range(1, 3):
        ports.candidate.setdefault('corrections', []).append(
            dict(tree=result['candidate']['tree'], feedback=f'Correction {index}'))
        result = launch_pair(packet, state, ports=ports)
        assert result['status'] == 'candidate_prepared', result
    assert len(observed) == 3
    assert launch_pair(packet, state, ports=ports) == result
    assert len(observed) == 3
    ports.candidate['corrections'].append(dict(tree=result['candidate']['tree'], feedback='Fourth'))
    refused = launch_pair(packet, state, ports=ports)
    assert refused['status'] == 'stopped'
    assert refused['reason'] == 'repair_budget_exhausted'
    assert len(observed) == 3 and remote.effects == ['claim'] and runners == []


def test_main_drift_after_candidate_refuses_readback(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    assert launch_pair(packet, state, ports=ports)['status'] == 'candidate_prepared'
    original = ports.github
    ports.github = lambda args: (dict(sha='f' * 40, commit=dict(tree=dict(sha=packet['initial_tree'])))
        if args[-1].endswith('/commits/main') else original(args))
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert result['reason'] == 'queue_source_base_changed'
    assert len(observed) == 1 and remote.effects == ['claim']


def test_confirmed_claim_with_lost_response_is_read_back_without_post(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    original = ports.post
    def lost(*args):
        original(*args)
        raise OSError('lost response')
    ports.post = lost
    state = tmp_path / 'entry.sqlite'
    assert launch_pair(packet, state, ports=ports)['status'] != 'candidate_prepared'
    assert ports.http_calls == [] and remote.effects == ['claim']
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'candidate_prepared', result
    assert remote.effects == ['claim'] and runners == []


def test_mixed_write_is_rejected_atomically(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    ports.mixed_write = True
    state = tmp_path / 'entry.sqlite'
    result = launch_pair(packet, state, ports=ports)
    assert result['candidate']['tree'] == packet['initial_tree']
    assert result['candidate']['changed_paths'] == []
    from tools.cycle_recovery import Recovery
    assert Recovery(state).progress('queue-candidate:' + packet['tasks'][0]['run'])['edits'] == {}
    assert runners == [] and remote.effects == ['claim']


def test_lost_model_response_is_not_retried_after_restart(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    ports.fail_model = True
    state = tmp_path / 'entry.sqlite'
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped'
    assert 'SECRET' not in json.dumps(result)
    assert len(ports.http_calls) == 1
    ports.fail_model = False
    assert launch_pair(packet, state, ports=ports) == result
    assert len(ports.http_calls) == 1 and remote.effects == ['claim'] and runners == []


@pytest.mark.parametrize('change', ['revoke', 'expiry', 'identity'])
def test_each_turn_rechecks_permission_and_rejects_inflight_changes(tmp_path, monkeypatch, change):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    def changed():
        if change == 'revoke':
            ports.permission()['revoked'] = True
        elif change == 'expiry':
            monkeypatch.setattr('tools.orbita_pilot_worker._now', lambda: 5500)
        else:
            ports.identity = lambda: {}
    ports.on_response = changed
    result = launch_pair(packet, tmp_path / 'entry.sqlite', ports=ports)
    assert result['status'] == 'stopped'
    assert len(ports.http_calls) == 1 and observed == runners == []


def test_unknown_claim_cannot_send_another_post(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    sends = []
    def lost(*args):
        sends.append(args)
        raise OSError('unknown transport outcome')
    ports.post = lost
    state = tmp_path / 'entry.sqlite'
    for _ in range(2):
        result = launch_pair(packet, state, ports=ports)
        assert result['status'] == 'claim_unconfirmed', result
    assert len(sends) == 1 and ports.http_calls == runners == []
