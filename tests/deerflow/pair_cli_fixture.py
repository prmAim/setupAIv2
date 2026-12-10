"""Operator files and HTTP service adapter for the full pair CLI tests."""
import base64
import contextlib
import io
import json

from tools import orbita_operator, orbita_pair_runtime as runtime
from tools.cycle_recovery import fingerprint


def cli_fixture(tmp_path, monkeypatch, packet, ports, state):
    root = tmp_path / 'operator'
    root.mkdir(mode=0o700)
    def write(name, data):
        path = root / name
        path.write_text(json.dumps(data))
        path.chmod(0o600)
    documents = {'approval.json': ports.permission(), 'runtime.json': ports.identity(),
        'candidate.json': dict(packet=fingerprint(packet), goal=ports.candidate['goal'],
                               parent_date=ports.candidate['parent_date']),
        'base.json': dict(files={p: base64.b64encode(b).decode() for p, b in ports.candidate['baseline'].items()},
                          modes=ports.candidate['modes']),
        'it-grant.json': ports.it.grant(), 'it-review.json': ports.it.review(),
        'evidence.json': ports.evidence.read()}
    for name, data in documents.items():
        write(name, data)
    for name, content in [('issue.md', ports.candidate['issue_body']), ('token', 'fixture-token')]:
        (root / name).write_text(content)
        (root / name).chmod(0o600)
    monkeypatch.setattr(runtime, 'ROOT', root)
    monkeypatch.setattr(runtime, 'TOKEN_PATH', root / 'token')
    monkeypatch.setenv('SETUPAIV2_QUEUE_OPERATOR_COMMIT', packet['operator_commit'])
    monkeypatch.setenv('SETUPAIV2_QUEUE_RUNTIME_IMAGE', packet['runtime_image'])
    calls = []
    def transport(token, method, path, payload=None):
        assert token == 'fixture-token'
        calls.append((method, path, payload))
        if path == 'user':
            return dict(type='User', id=packet['owner'])
        if path == 'graphql':
            if 'issue(' in payload['query']:
                return ports.github(['graphql', 'number=' + str(payload['variables']['number'])])[0]
            return ports.publication.request(method, path, payload)
        if method == 'POST' and '/comments' in path and payload['body'].startswith('<!-- setupai:claim'):
            return ports.post(packet['repository'], int(path.split('/')[-2]), payload['body'])
        if '/issues/' in path and (method != 'GET' or '/comments?' in path):
            return ports.completion.request(method, path, payload)
        if '&page=' in path:
            return ports.github(['--method', 'GET', '--paginate', '--slurp', path.split('&page=')[0]])[0]
        if '/actions/' in path:
            return ports.completion.request(method, path, payload)
        if '/git/' in path and not (path.endswith('/git/commits/' + packet['initial_revision'])
                                   or path.endswith('/git/ref/heads/main')) or '/pulls' in path or '/rules/' in path or '/check-runs?' in path:
            if getattr(ports, 'publication', None) is not None:
                return ports.publication.request(method, path, payload)
        return ports.github(['--method', 'GET', path])
    monkeypatch.setattr('tools.cycle_closeout_https._request', transport)
    monkeypatch.setattr('tools.verify_orbita_postgres.run_reviewed', ports.it.runner)
    packet_file = tmp_path / 'packet.json'
    packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    def invoke():
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file), '--state', str(state)])
        return code, json.loads(output.getvalue())
    return invoke, write, calls
