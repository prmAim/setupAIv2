"""Tests for the host end of the detached review's private provider socket."""
import unittest
from unittest.mock import patch


class ReviewRouteTests(unittest.TestCase):
    def test_closed_permission_prevents_socket_and_dial(self):
        from tools.orbita_review_route import provider_socket
        with patch('tools.orbita_review_route.socket.create_connection') as dial:
            with self.assertRaises(PermissionError), provider_socket(lambda: False):
                self.fail('closed permission offered a route')
            dial.assert_not_called()

    def test_client_cannot_supply_the_remote_destination(self):
        import os
        import socket
        from tools.orbita_review_route import provider_socket
        if os.name != 'posix':
            self.skipTest('WSL host socket')
        client_side, peer = socket.socketpair()
        with peer, patch('tools.orbita_review_route.socket.create_connection', return_value=client_side) as dial:
            with provider_socket(lambda: True) as path, socket.socket(socket.AF_UNIX) as client:
                peer.settimeout(5)
                client.settimeout(5)
                client.connect(str(path/'provider.sock'))
                client.sendall(b'fixture TLS bytes')
                self.assertEqual(peer.recv(32), b'fixture TLS bytes')
                peer.sendall(b'reply')
                self.assertEqual(client.recv(5), b'reply')
            self.assertEqual(dial.call_args.args[0], ('chatgpt.com', 443))
            self.assertEqual(dial.call_count, 1)

    def test_routed_worker_uses_only_the_dedicated_readonly_auth_volume(self):
        from contextlib import nullcontext
        from pathlib import Path
        from types import SimpleNamespace
        from tools import orbita_review_route as route
        worker = ['--network=none','--entrypoint','worker','image']
        with patch.object(route, 'container_args', return_value=nullcontext(worker)), \
             patch.object(route, 'validated_grant', return_value={'expires':2**31}), \
             patch.object(route, 'provider_socket', return_value=nullcontext(Path.cwd())), \
             patch.object(route.subprocess, 'check_output', side_effect=[route.AUTH_VOLUME,'a'*64]) as output, \
             patch.object(route.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(route.run_granted_review(Path.cwd(),Path.cwd(),'a'*40),0)
        argv = output.call_args.args[0]
        self.assertEqual(run.call_args.args[0][-3:], ['rm','-f','a'*64])
        self.assertIn(f'type=volume,source={route.AUTH_VOLUME},target=/run/codex,readonly,volume-nocopy',argv)
        self.assertIn(f'type=bind,source={Path.cwd()},target=/review-route,readonly',argv)
        self.assertEqual(argv[-len(worker):],worker)

    def test_deadline_removes_owned_container(self):
        import subprocess
        from contextlib import nullcontext
        from pathlib import Path
        from tools import orbita_review_route as route
        with patch.object(route, 'container_args', return_value=nullcontext(['--rm','image'])), \
             patch.object(route, 'validated_grant', return_value={'expires':2**31}), \
             patch.object(route, 'provider_socket', return_value=nullcontext(Path.cwd())), \
             patch.object(route.subprocess, 'check_output', side_effect=[route.AUTH_VOLUME,'a'*64]), \
             patch.object(route.subprocess, 'run', side_effect=[subprocess.TimeoutExpired('start',1),None]) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                route.run_granted_review(Path.cwd(),Path.cwd(),'a'*40)
        self.assertEqual(run.call_args.args[0][-3:], ['rm','-f','a'*64])
