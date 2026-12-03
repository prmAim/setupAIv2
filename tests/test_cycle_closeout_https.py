"""Operator-bound closeout composition. Every HTTPS connection is replaced."""
import http.client
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_cycle_closeout import GOAL, complete
from tests.test_cycle_closeout_github import API, Crash
from tools.cycle_closeout_https import closeout_factory
from tools.cycle_recovery import Recovery


IDENTITY = dict(repository_id=71, issue_node_id='issue-1')
CLAIM = dict(repo='fixture/orbita', number=1, owner=123, claim_id=100)


class Wire:
    def __init__(self):
        self.api = API()
        self.actor = dict(id=123, type='User')
        self.sent = []
        self.closed = 0
        self.patch_failure = None

    def connection(self, host, *, timeout):
        if host != 'api.github.com' or timeout <= 0:
            raise AssertionError('unexpected destination')
        wire = self

        class Connection:
            def request(self, method, path, body=None, headers=None):
                if headers.get('Authorization') != 'Bearer fixture-token':
                    raise AssertionError('unexpected authorization')
                wire.sent.append((method, path))
                self.method, self.path = method, path
                self.payload = json.loads(body) if body is not None else None

            def getresponse(self):
                if self.path == '/user':
                    data = wire.actor
                else:
                    try:
                        data = wire.api.request(self.method, self.path[1:], self.payload)
                    except Crash:
                        raise http.client.RemoteDisconnected('simulated response loss')
                    if self.method == 'PATCH' and wire.patch_failure == 'disconnect':
                        raise http.client.RemoteDisconnected('simulated response loss')
                body = json.dumps(data).encode()
                framing = f'Content-Length: {len(body)}'
                if self.method == 'PATCH':
                    framing = {'short': f'Content-Length: {len(body) + 16}',
                               'invalid': 'Content-Length: -1',
                               'duplicate': framing + '\r\nContent-Length: 1'}.get(wire.patch_failure, framing)
                status = 201 if self.method == 'POST' else 200
                raw = f'HTTP/1.1 {status} OK\r\n{framing}\r\n\r\n'.encode() + body
                sock = Mock()
                sock.makefile.return_value = io.BytesIO(raw)
                response = http.client.HTTPResponse(sock)
                response.begin()
                return response

            def close(self):
                wire.closed += 1

        return Connection()


def factory():
    return closeout_factory(GOAL, identity=IDENTITY, body='Owner checklist', checked=[],
                            owner=123, token='fixture-token')


class CloseoutHTTPSTests(unittest.TestCase):
    def test_controller_recovers_lost_comment_without_transport_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'controller.sqlite'
            wire = Wire()
            with patch('http.client.HTTPSConnection', side_effect=wire.connection):
                for _ in range(2):
                    adapter = factory()(CLAIM, GOAL, IDENTITY, Recovery(path))
                    self.assertEqual(complete(path, adapter)['next_action'], 'closeout_confirmed')
            self.assertEqual(wire.api.writes, ['POST', 'PATCH'])
            self.assertEqual(wire.closed, len(wire.sent))

    def test_unconfirmed_patch_never_retries_or_certifies_closed_state(self):
        for failure in ('disconnect', 'short', 'invalid', 'duplicate'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'controller.sqlite'
                wire = Wire()
                wire.patch_failure = failure
                with patch('http.client.HTTPSConnection', side_effect=wire.connection):
                    for _ in range(2):
                        adapter = factory()(CLAIM, GOAL, IDENTITY, Recovery(path))
                        self.assertEqual(complete(path, adapter)['next_action'], 'stop')
                self.assertEqual(wire.api.writes, ['POST', 'PATCH'])

    def test_wrong_identity_stops_before_network_and_wrong_actor_before_issue(self):
        wire = Wire()
        with patch('http.client.HTTPSConnection', side_effect=wire.connection):
            with self.assertRaises(PermissionError):
                factory()(CLAIM, GOAL, IDENTITY | dict(repository_id=72), None)
            self.assertEqual(wire.sent, [])
            wire.actor['id'] = 124
            with self.assertRaises(PermissionError):
                factory()(CLAIM, GOAL, IDENTITY, None)
            self.assertEqual(wire.sent, [('GET', '/user')])

    def test_rejects_redirect_and_does_not_forward_credentials(self):
        connection = Mock()
        connection.getresponse.return_value.status = 307
        with patch('http.client.HTTPSConnection', return_value=connection) as connect:
            with self.assertRaises(ConnectionError):
                factory()(CLAIM, GOAL, IDENTITY, None)
        connect.assert_called_once_with('api.github.com', timeout=60)
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_rate_limit_and_denied_access_stop_without_retry(self):
        for status, headers, error in [(403, {'X-RateLimit-Remaining': '0'}, ConnectionError),
                                       (403, {'Retry-After': '15'}, ConnectionError),
                                       (429, {}, ConnectionError), (403, {}, PermissionError)]:
            with self.subTest(status=status, headers=headers):
                connection = Mock()
                response = connection.getresponse.return_value
                response.status = status
                response.getheader.side_effect = headers.get
                with patch('http.client.HTTPSConnection', return_value=connection):
                    with self.assertRaises(error):
                        factory()(CLAIM, GOAL, IDENTITY, None)
                connection.request.assert_called_once()
                connection.close.assert_called_once()

    def test_rejects_out_of_scope_requests_before_opening_connection(self):
        wire = Wire()
        with patch('http.client.HTTPSConnection', side_effect=wire.connection):
            remote = factory()(CLAIM, GOAL, IDENTITY, None)
            for method, path, payload in [
                ('GET', '//example.invalid', None),
                ('POST', API.path.replace('/1', '/2') + '/comments', {'body': 'text'}),
                ('PATCH', API.path, {'state': 'closed', 'title': 'edit'}),
                ('GET', API.path + '/comments?per_page=100&page=1&other=2', None),
            ]:
                with self.subTest(path=path), self.assertRaises(PermissionError):
                    remote.request(method, path, payload)
        self.assertEqual(wire.sent, [('GET', '/user')])
