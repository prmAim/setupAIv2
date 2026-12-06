"""Full detached role over verified TLS in a network-disabled runtime."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import socket
import ssl
import subprocess
from threading import Thread
import time

import certifi
import pytest

from test_managed_codex import home, write_auth, event
from test_scoped_review_worker import package
from tools import orbita_review_provider as provider
from tools import orbita_review_worker as worker
from tools.orbita_pilot_worker import PilotStop
from tools.orbita_review_route import provider_socket


@pytest.mark.parametrize('trusted', [False, True])
def test_fixed_tls_route(package, home, tmp_path, monkeypatch, trusted):
    import os
    _, ctx = worker.load_input(package)
    now = int(time.time())
    grant = tmp_path/'grant.json'
    grant.write_text(json.dumps(dict(authorized=True, action='review-published', packet=worker.INPUT_DIGEST,
                                     start=now, expires=now+3600, worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])))
    write_auth(home, expires=now+7200)
    cert, key = tmp_path/'cert.pem', tmp_path/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=chatgpt.com',
                    '-addext','subjectAltName=DNS:chatgpt.com','-keyout',key,'-out',cert],check=True,capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert,key)
    requests, destinations = [], []
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.headers['Host'], self.path, request['model'], request['reasoning']['effort']))
            verdict = json.dumps(dict(head=ctx['head'], approved=True, findings=[]))
            message = dict(type='message', content=[dict(type='output_text', text=verdict)])
            if len(requests)==1:
                message = dict(type='function_call', name='read_file', call_id='skill',
                               arguments=json.dumps({'path':'/bundle/skills/custom/code-review/SKILL.md'}))
            else:
                assert any(item.get('call_id')=='skill' and item.get('type')=='function_call_output'
                           for item in request['input'])
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.end_headers()
            self.wfile.write(('data: '+json.dumps(event([message]))+'\n\n').encode())

    with HTTPServer(('127.0.0.1',0),Fixture) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        original = socket.create_connection
        def fixture_dial(address, timeout):
            destinations.append(address)
            return original(server.server_address,timeout=timeout)
        monkeypatch.setattr(socket,'create_connection',fixture_dial)
        if trusted:
            monkeypatch.setattr(certifi,'where',lambda: str(cert))
        try:
            with provider_socket(lambda: True) as directory:
                monkeypatch.setattr(provider,'PROVIDER_SOCKET',str(directory/'provider.sock'))
                def invoke():
                    return worker.run_review(package,grant,tmp_path,Path('/bundle'))
                if trusted:
                    receipt = invoke()
                    assert receipt['head']==ctx['head'] and receipt['approved']
                    assert invoke()==receipt
                else:
                    with pytest.raises(PilotStop):
                        invoke()
        finally:
            server.shutdown()
            thread.join(2)
    assert destinations==[('chatgpt.com',443)] * (2 if trusted else 1)
    assert requests==([('chatgpt.com','/backend-api/codex/responses','gpt-6.2-astra','medium')]*2 if trusted else [])
