"""Default CLI factory with operator-owned files and external transports replaced."""
import base64
import contextlib
import io
import json
import pytest
import os
import subprocess
import sys

from test_orbita_pair_candidate import pair_fixture
from tools import orbita_operator
from tools.cycle_recovery import fingerprint


@pytest.mark.parametrize('damage', [None, 'revoked', 'permissions', 'identity', 'tree', 'files-list'])
def test_default_cli_builds_real_github_and_model_adapters(tmp_path, monkeypatch, damage):
    from tools import orbita_pair_runtime as runtime
    packet, services, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    root = tmp_path / 'operator'
    root.mkdir(mode=0o700)
    token = root / 'github-token'
    token.write_text('fixture-token')
    files = {
        'approval.json': services.permission(), 'runtime.json': services.identity(),
        'candidate.json': dict(packet=fingerprint(packet), goal=services.candidate['goal'],
                               parent_date=services.candidate['parent_date'], corrections=[]),
        'base.json': dict(files={p: base64.b64encode(b).decode() for p, b in services.candidate['baseline'].items()},
                          modes=services.candidate['modes']),
    }
    for name, data in files.items():
        (root / name).write_text(json.dumps(data))
    (root / 'issue.md').write_text('')
    for file in root.iterdir():
        file.chmod(0o600)
    if damage == 'revoked':
        (root / 'approval.json').write_text(json.dumps(files['approval.json'] | dict(revoked=True)))
    elif damage == 'permissions':
        (root / 'approval.json').chmod(0o644)
    elif damage == 'identity':
        (root / 'runtime.json').write_text(json.dumps(files['runtime.json'] | dict(operator_commit='f' * 40)))
    elif damage == 'tree':
        (root / 'base.json').write_text(json.dumps(dict(files={}, modes={})))
    elif damage == 'files-list':
        (root / 'base.json').write_text(json.dumps(dict(files=[], modes={})))
    monkeypatch.setattr(runtime, 'ROOT', root)
    monkeypatch.setattr(runtime, 'TOKEN_PATH', token)
    monkeypatch.setenv('SETUPAIV2_QUEUE_OPERATOR_COMMIT', packet['operator_commit'])
    monkeypatch.setenv('SETUPAIV2_QUEUE_RUNTIME_IMAGE', packet['runtime_image'])
    calls = []
    def request(secret, method, path, payload=None):
        assert secret == 'fixture-token'
        calls.append((method, path))
        if path == 'user':
            return dict(id=packet['owner'], type='User')
        if path == 'graphql':
            return services.github(['graphql', 'number=' + str(payload['variables']['number'])])[0]
        if method == 'POST':
            assert path == 'repos/prmAim/orbita/issues/20/comments'
            return services.post(packet['repository'], 20, payload['body'])
        if '&page=' in path:
            return services.github(['--method', 'GET', '--paginate', '--slurp', path.split('&page=')[0]])[0]
        return services.github(['--method', 'GET', path])
    monkeypatch.setattr('tools.cycle_closeout_https._request', request)
    packet_file = tmp_path / 'packet.json'
    packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    state = tmp_path / 'state'
    state.mkdir()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file),
                                    '--state', str(state / 'controller.sqlite')])
    result = json.loads(output.getvalue())
    if damage:
        assert code == 1 and result['status'] == 'stopped', result
        assert calls == services.http_calls == remote.effects == []
        return
    assert code == 0 and result['status'] == 'waiting_it', result
    assert result['it']['context']['tree'] == result['candidate']['tree']
    assert calls.count(('POST', 'repos/prmAim/orbita/issues/20/comments')) == 1
    assert len(services.http_calls) == 4 and remote.effects == ['claim'] and runners == []
    # The default factory retains the real broker; only Docker IO and the
    # isolated runner are replaced. No host socket or credential mount exists.
    from test_orbita_pair_it import approve, runner_for
    from tools import verify_orbita_postgres as broker
    from pathlib import Path
    from types import SimpleNamespace
    records = {}
    approve(packet, result['it'], records)
    for name, record in [('it-review.json', records['review']), ('it-grant.json', records['grant'])]:
        (root / name).write_text(json.dumps(record))
        (root / name).chmod(0o600)
    commands = []
    def docker(deadline, *args, **kwargs):
        commands.append(args)
        deadline.timeout(3600)
        if args[:2] == ('image', 'save'):
            Path(args[3]).write_bytes(b'synthetic archive')
        return SimpleNamespace(returncode=0, stdout=(packet['engine_images'].get(args[-1], '') + '\n').encode())
    synthetic = runner_for(packet, runners)
    def isolated(files, modes, image, *, commands, deadline, admission, it_network):
        assert image == packet['runner_image'] and it_network.startswith('orbita-it-')
        return synthetic(files, modes, commands, deadline=deadline, admission=admission)
    monkeypatch.setattr(broker, 'docker_command', docker)
    monkeypatch.setattr(broker, 'run', isolated)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file),
                                    '--state', str(state / 'controller.sqlite')])
    checked = json.loads(output.getvalue())
    assert code == 1 and checked['status'] == 'partial', checked
    assert len(runners) == 2
    assert sum(c[:2] == ('network', 'create') for c in commands) == 2
    assert sum(c[:2] == ('rm', '-fv') for c in commands) == 2
    assert sum(c[:2] == ('network', 'rm') for c in commands) == 2
    assert not any(v in ('-v', '--volume', '--mount') for c in commands for v in c)
    from test_orbita_pair_evidence import reports_for, approved_review
    (root / 'evidence.json').write_text(json.dumps(reports_for(checked)))
    (root / 'evidence.json').chmod(0o600)
    services.result_review = approved_review
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file),
                                    '--state', str(state / 'controller.sqlite')])
    sufficient = json.loads(output.getvalue())
    assert code == 0 and sufficient['status'] == 'evidence_ready', sufficient
    assert sufficient['closed_stages'] == ['publication', 'closeout', 'handoff']
    assert len(services.review_contexts) == 1
    from tools.orbita_operator_queue import ScopeStop
    adapter = runtime.default_pair_ports(packet)
    before = list(calls)
    for repo, number in [('prmAim/orbita', 21), ('prmAim/other', 20)]:
        with pytest.raises(ScopeStop, match='queue_github_route_denied'):
            adapter.post(repo, number, 'untrusted body')
    assert calls == before
    approval = (root / 'approval.json').read_bytes()
    (root / 'approval.json').write_text(json.dumps(files['approval.json'] | dict(revoked=True)))
    def invoke():
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file),
                                  '--state', str(state / 'controller.sqlite')])
        return json.loads(output.getvalue())
    stopped = invoke()
    assert stopped['status'] == 'stopped'
    (root / 'approval.json').write_bytes(approval)
    assert invoke() == stopped
    assert calls == before and len(services.http_calls) == 5
    script = '''import json, sys
from pathlib import Path
from tools import orbita_operator, orbita_operator_packet as packets, orbita_pair_runtime as runtime
from tools import cycle_closeout_https as https
packet_file, state, root = map(Path, sys.argv[1:])
packet = json.loads(packet_file.read_text())['packet']
packets.OWNER = packet['owner']
packets.TREE = packet['initial_tree']
packets.ISSUES = {t['issue']: (t['node_id'], t['body_sha256']) for t in packet['tasks']}
runtime.ROOT = root
runtime.TOKEN_PATH = root / 'github-token'
def forbidden(*args, **kwargs): raise AssertionError('stopped run touched transport')
https._request = forbidden
orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file), '--state', str(state)])
'''
    resumed = subprocess.run([sys.executable, '-B', '-c', script, str(packet_file),
                              str(state / 'controller.sqlite'), str(root)],
                             capture_output=True, text=True, timeout=10)
    assert resumed.returncode == 0, resumed.stderr
    assert json.loads(resumed.stdout) == stopped


def test_special_operator_file_is_refused_without_waiting_for_writer(tmp_path):
    fifo = tmp_path / 'approval.json'
    os.mkfifo(fifo, 0o600)
    script = ('from tools.orbita_pair_runtime import private_bytes; '
              'from tools.orbita_operator_queue import ScopeStop; import sys\n'
              'try: private_bytes(sys.argv[1])\n'
              'except ScopeStop as error: print(str(error))\n')
    result = subprocess.run([sys.executable, '-B', '-c', script, str(fifo)],
                            capture_output=True, text=True, timeout=3)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'queue_private_input_invalid'
