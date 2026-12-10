"""Unchanged completion through the admitted operator entry and real adapters."""
import json
import pytest
from types import SimpleNamespace

from test_orbita_pair_it import it_fixture, approve
from test_orbita_pair_evidence import reports_for, approved_review
from tools.orbita_pair_admission import launch_task as launch_pair
from tools.orbita_queue_evidence import matrix
from tools.cycle_recovery import completion_ready


def closeout_fixture(tmp_path, monkeypatch, *, previous=None, changed=False):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    ports.replacement = None if changed else 'class Fixture {}\n'
    ports.candidate['goal']['criteria'] = [r['criterion'] for r in matrix(20)]
    original = ports.github
    def github(args):
        result = original(args)
        if args[-1].endswith('/issues/20'):
            result = result | dict(updated_at='now', state_reason=remote.issue['state_reason'])
        elif args[-1].endswith('/issues/21'):
            result = result | dict(state='open')
        return result
    # Additional REST metadata is not part of the selection snapshot.
    ports.github = github
    from tools.orbita_pair_admission import read_sources
    from tools.cycle_recovery import fingerprint
    packet['source_digest'] = fingerprint(read_sources(packet, github))
    ports.permission()['packet'] = fingerprint(packet)
    calls = []
    runs = [dict(id=i, workflow_id=int(k), path=v, repository=dict(full_name=packet['repository']),
        head_sha=packet['initial_revision'], head_branch='main', event='push', run_attempt=1,
        status='completed', conclusion='success',
        html_url=f'https://github.com/{packet["repository"]}/actions/runs/{i}')
        for i, (k, v) in enumerate(packet['main_ci'].items(), 100)]
    def request(method, path, payload=None):
        calls.append((method, path, payload))
        if '/actions/runs' in path:
            assert method == 'GET'
            return dict(total_count=len(runs), workflow_runs=runs) if '?' in path else next(
                r for r in runs if path.endswith('/' + str(r['id'])))
        if method == 'POST':
            assert path == 'repos/prmAim/orbita/issues/20/comments'
            remote.comments.append(dict(id=55, body=payload['body'], user=dict(id=123),
                created_at='now', updated_at='now'))
            remote.effects.append('comment')
            return remote.comments[-1]
        if method == 'PATCH':
            assert path == 'repos/prmAim/orbita/issues/20'
            assert payload == dict(state='closed', state_reason='completed')
            remote.issue.update(payload)
            remote.effects.append('close')
            return github(['--method', 'GET', path])
        if '/comments?' in path:
            return [r | dict(issue_url='https://api.github.com/repos/prmAim/orbita/issues/20')
                    for r in remote.comments]
        return github(['--method', 'GET', path])
    ports.completion = SimpleNamespace(request=request)
    ports.evidence = SimpleNamespace(read=lambda: None)
    ports.result_review = approved_review
    state = tmp_path / 'entry.sqlite'
    if previous is not None:
        state = previous / 'entry.sqlite'
        saved = json.loads((previous / 'remote.json').read_text())
        remote.comments, remote.effects, remote.issue = saved['comments'], saved['effects'], saved['issue']
        document = json.loads((previous / 'reports.json').read_text())
        approve(packet, dict(context=document['context'], binding=fingerprint(document['context'])), records)
        ports.evidence.read = lambda: document
        return packet, ports, remote, runners, state, calls, runs
    waiting = launch_pair(packet, state, ports=ports)
    assert waiting['status'] == 'waiting_it', waiting
    approve(packet, waiting['it'], records)
    checked = launch_pair(packet, state, ports=ports)
    assert checked['status'] == 'partial', checked
    document = reports_for(checked)
    ports.evidence.read = lambda: document
    return packet, ports, remote, runners, state, calls, runs


def test_unchanged_main_closes_once_with_real_ci_and_issue_contracts(tmp_path, monkeypatch):
    packet, ports, remote, runners, state, calls, runs = closeout_fixture(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    assert result['closed_stages'] == ['publication', 'handoff']
    assert completion_ready(result['completion'])
    assert result['completion']['verified_main'] == packet['initial_revision']
    assert 'merge_commit' not in result['completion']
    assert remote.effects == ['claim', 'comment', 'close']
    assert len(runners) == 2 and len(ports.review_contexts) == 1
    assert launch_pair(packet, state, ports=ports) == result


@pytest.mark.parametrize('kind', ['POST', 'PATCH'])
def test_lost_write_response_reconciles_without_repeating_effect(tmp_path, monkeypatch, kind):
    packet, ports, remote, runners, state, calls, runs = closeout_fixture(tmp_path, monkeypatch)
    original = ports.completion.request
    def request(method, path, payload=None):
        answer = original(method, path, payload)
        if method == kind:
            raise ConnectionError('SECRET lost response')
        return answer
    ports.completion.request = request
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    assert completion_ready(result['completion'])
    assert launch_pair(packet, state, ports=ports) == result
    assert remote.effects == ['claim', 'comment', 'close']


def test_default_cli_supplies_completion_transports(tmp_path, monkeypatch):
    import base64
    import contextlib
    import io
    from tools import orbita_pair_runtime as runtime, orbita_operator
    from tools.cycle_recovery import Recovery, fingerprint
    packet, ports, remote, runners, state, calls, runs = closeout_fixture(tmp_path, monkeypatch)
    root = tmp_path / 'operator'
    root.mkdir(mode=0o700)
    records = {}
    approve(packet, Recovery(state).progress('queue-it-wait:' + packet['tasks'][0]['run'])['it'], records)
    documents = {'approval.json': ports.permission(), 'runtime.json': ports.identity(),
        'candidate.json': dict(packet=fingerprint(packet), goal=ports.candidate['goal'],
                               parent_date=ports.candidate['parent_date'], corrections=[]),
        'base.json': dict(files={p: base64.b64encode(b).decode() for p, b in ports.candidate['baseline'].items()},
                          modes=ports.candidate['modes']),
        'it-grant.json': records['grant'], 'it-review.json': records['review'],
        'evidence.json': ports.evidence.read()}
    for name, document in documents.items():
        (root / name).write_text(json.dumps(document))
    (root / 'issue.md').write_text('')
    (root / 'token').write_text('fixture-token')
    for path in root.iterdir():
        path.chmod(0o600)
    monkeypatch.setattr(runtime, 'ROOT', root)
    monkeypatch.setattr(runtime, 'TOKEN_PATH', root / 'token')
    monkeypatch.setenv('SETUPAIV2_QUEUE_OPERATOR_COMMIT', packet['operator_commit'])
    monkeypatch.setenv('SETUPAIV2_QUEUE_RUNTIME_IMAGE', packet['runtime_image'])
    def transport(token, method, path, payload=None):
        assert token == 'fixture-token'
        if path == 'user':
            return dict(type='User', id=packet['owner'])
        if '/issues?state=' in path:
            return []  # This stage fixture intentionally has no next task.
        return ports.completion.request(method, path, payload)
    monkeypatch.setattr('tools.cycle_closeout_https._request', transport)
    packet_file = tmp_path / 'packet.json'
    packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    def invoke():
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file), '--state', str(state)])
        return code, json.loads(output.getvalue())
    code, result = invoke()
    assert code == 1 and result['status'] == 'stopped', result
    assert result['reason'] == 'queue_empty'
    assert completion_ready(Recovery(state).progress('queue-handoff-result:' + packet['tasks'][0]['run'])['completion'])
    assert invoke() == (code, result)
    assert remote.effects == ['claim', 'comment', 'close']


@pytest.mark.parametrize('damage', ['missing', 'sha', 'branch', 'event', 'path', 'repository', 'failed'])
def test_insufficient_ci_leaves_issue_open_and_stops_continuation(tmp_path, monkeypatch, damage):
    packet, ports, remote, _, state, _, runs = closeout_fixture(tmp_path, monkeypatch)
    if damage == 'missing':
        runs.pop()
    else:
        key, value = {'sha': ('head_sha', 'f' * 40), 'branch': ('head_branch', 'other'),
            'event': ('event', 'pull_request'), 'path': ('path', '.github/workflows/other.yml'),
            'repository': ('repository', dict(full_name='other/repo')), 'failed': ('conclusion', 'failure')}[damage]
        runs[0][key] = value
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert remote.issue['state'] == 'open' and remote.effects == ['claim']
    assert launch_pair(packet, state, ports=ports) == result


@pytest.mark.parametrize('elapsed', [1799, 1800])
def test_ci_wait_uses_original_budget_across_entry_calls(tmp_path, monkeypatch, elapsed):
    packet, ports, remote, _, state, _, runs = closeout_fixture(tmp_path, monkeypatch)
    from tools import orbita_pilot_worker as clock
    now = [100]
    monkeypatch.setattr(clock, '_now', lambda: now[0])
    runs[0].update(status='in_progress', conclusion=None)
    waiting = launch_pair(packet, state, ports=ports)
    assert waiting['status'] == 'waiting_ci', waiting
    assert remote.effects == ['claim']
    now[0] += elapsed
    runs[0].update(status='completed', conclusion='success')
    resumed = launch_pair(packet, state, ports=ports)
    assert resumed['status'] == ('completed' if elapsed == 1799 else 'stopped'), resumed
    assert remote.effects == (['claim', 'comment', 'close'] if elapsed == 1799 else ['claim'])
    if elapsed == 1800:
        assert resumed['reason'] == 'ci_deadline_exceeded'


@pytest.mark.parametrize('change', ['revoked', 'main', 'foreign-comment'])
def test_change_after_report_blocks_close_and_is_durable(tmp_path, monkeypatch, change):
    packet, ports, remote, _, state, calls, _ = closeout_fixture(tmp_path, monkeypatch)
    original, github = ports.completion.request, ports.github
    drift = [False]
    def read(args):
        answer = github(args)
        if drift[0] and args[-1].endswith('/commits/main'):
            answer['sha'] = 'f' * 40
        return answer
    ports.github = read
    def request(method, path, payload=None):
        answer = original(method, path, payload)
        if method == 'POST':
            if change == 'revoked':
                ports.permission()['revoked'] = True
            elif change == 'main':
                drift[0] = True
            else:
                remote.comments.append(dict(id=56, body='Changed requirements', user=dict(id=999, type='User'),
                                            created_at='now', updated_at='now'))
        return answer
    ports.completion.request = request
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['status'] == 'stopped', stopped
    assert remote.issue['state'] == 'open' and remote.effects == ['claim', 'comment']
    assert not any(method == 'PATCH' for method, _, _ in calls)
    assert launch_pair(packet, state, ports=ports) == stopped


@pytest.mark.parametrize('damage', ['incomplete', 'findings'])
def test_unproven_unchanged_result_never_observes_ci_or_writes_closeout(tmp_path, monkeypatch, damage):
    packet, ports, remote, _, state, calls, _ = closeout_fixture(tmp_path, monkeypatch)
    if damage == 'incomplete':
        ports.evidence.read()['reports'].pop()
    else:
        ports.result_review = lambda context: approved_review(context) | dict(findings=['Unproven result'])
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == ('partial' if damage == 'incomplete' else 'stopped'), result
    assert calls == [] and remote.effects == ['claim'] and remote.issue['state'] == 'open'


def test_completed_readback_survives_main_advance_and_expired_permission(tmp_path, monkeypatch):
    packet, ports, remote, _, state, _, _ = closeout_fixture(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    from tools import orbita_pilot_worker as clock
    monkeypatch.setattr(clock, '_now', lambda: 20000)
    ports.permission()['revoked'] = True
    def unavailable(*args, **kwargs):
        raise AssertionError('completed readback touched live transport')
    ports.github = ports.completion.request = unavailable
    assert launch_pair(packet, state, ports=ports) == result
    assert remote.effects == ['claim', 'comment', 'close']


def closeout_process(root, action):
    import os
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(dir=root) as temporary, pytest.MonkeyPatch.context() as patch:
        packet, ports, remote, runners, state, calls, runs = closeout_fixture(
            root if action == 'prepare' else Path(temporary), patch,
            previous=None if action == 'prepare' else root)
        def snapshot():
            (root / 'remote.json').write_text(json.dumps(dict(
                comments=remote.comments, effects=remote.effects, issue=remote.issue)))
        if action == 'prepare':
            snapshot()
            (root / 'reports.json').write_text(json.dumps(ports.evidence.read()))
            return
        original = ports.completion.request
        def request(method, path, payload=None):
            answer = original(method, path, payload)
            snapshot()
            if action == method:
                os._exit(24)
            return answer
        ports.completion.request = request
        result = launch_pair(packet, state, ports=ports)
        print(json.dumps(dict(result=result, model_calls=len(ports.http_calls),
                             runners=len(runners), effects=remote.effects)))


@pytest.mark.parametrize('write', ['POST', 'PATCH'])
def test_process_loss_after_write_recovers_without_reexecution(tmp_path, write):
    import subprocess
    import sys
    command = [sys.executable, '-B', '-c',
        'from test_orbita_pair_closeout import closeout_process; from pathlib import Path; import sys; '
        'closeout_process(Path(sys.argv[1]), sys.argv[2])', str(tmp_path)]
    def invoke(action):
        return subprocess.run(command + [action], capture_output=True, text=True, timeout=60)
    prepared = invoke('prepare')
    assert prepared.returncode == 0, prepared.stderr
    crashed = invoke(write)
    assert crashed.returncode == 24, crashed.stderr + crashed.stdout
    resumed = invoke('resume')
    assert resumed.returncode == 0, resumed.stderr
    result = json.loads(resumed.stdout)
    assert result['result']['status'] == 'completed', result
    assert completion_ready(result['result']['completion'])
    assert result['model_calls'] == result['runners'] == 0
    assert result['effects'] == ['claim', 'comment', 'close']
