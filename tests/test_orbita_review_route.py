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
        from tools import orbita_review_route as route
        worker = ['--network=none','--entrypoint','worker','image']
        with patch.object(route, 'container_args', return_value=nullcontext(worker)), \
             patch.object(route, 'validated_grant', return_value={'expires':2**31}), \
             patch.object(route, 'provider_socket', return_value=nullcontext(Path.cwd())), \
             patch.object(route.subprocess, 'check_output', side_effect=[route.AUTH_VOLUME,'a'*64]) as output, \
             patch.object(route.subprocess, 'Popen') as attach, \
             patch.object(route.subprocess, 'run') as run:
            attach.return_value.wait.return_value = 0
            self.assertEqual(route.run_granted_review(Path.cwd(),Path.cwd(),'a'*40),0)
        argv = output.call_args.args[0]
        self.assertEqual(run.call_args.args[0][-3:], ['rm','-f','a'*64])
        self.assertIn(f'type=volume,source={route.AUTH_VOLUME},target=/run/codex,readonly,volume-nocopy',argv)
        self.assertIn(f'type=bind,source={Path.cwd()},target=/review-route,readonly',argv)
        self.assertEqual(argv[-len(worker):],worker)

    def test_revocation_during_attach_removes_owned_container(self):
        import subprocess
        from contextlib import nullcontext
        from pathlib import Path
        from tools import orbita_review_route as route
        active = True
        def wait(timeout):
            nonlocal active
            active = False
            raise subprocess.TimeoutExpired('start',timeout)
        with patch.object(route, 'provider_socket', return_value=nullcontext(Path.cwd())), \
             patch.object(route.subprocess, 'check_output', side_effect=[route.AUTH_VOLUME,'a'*64]), \
             patch.object(route.subprocess, 'Popen') as attach, patch.object(route.subprocess, 'run') as run:
            attach.return_value.wait.side_effect = wait
            with self.assertRaises(PermissionError):
                route._run_worker(['docker'], {'expires':2**31}, lambda: active, ['--rm','image'])
        self.assertEqual(run.call_args.args[0][-3:], ['rm','-f','a'*64])

    def test_lost_create_reply_reconciles_only_its_named_label(self):
        import subprocess
        from contextlib import nullcontext
        from pathlib import Path
        from tools import orbita_review_route as route
        lost = subprocess.TimeoutExpired('create',1)
        with patch.object(route, 'provider_socket', return_value=nullcontext(Path.cwd())), \
             patch.object(route.subprocess, 'check_output', side_effect=[route.AUTH_VOLUME,lost,'c'*64]) as output, \
             patch.object(route.subprocess, 'run') as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                route._run_worker(['docker'], {'expires':2**31}, lambda: True, ['--rm','image'])
        create = output.call_args_list[1].args[0]
        lookup = output.call_args.args[0]
        self.assertIn('label='+create[create.index('--label')+1], lookup)
        self.assertIn('name=^/'+create[create.index('--name')+1]+'$', lookup)
        self.assertEqual(run.call_args.args[0][-3:], ['rm','-f','c'*64])

    def test_revoked_during_wait_for_bytes(self):
        import os
        import socket
        from threading import Event
        from tools import orbita_review_route as route
        if os.name != 'posix':
            self.skipTest('WSL host socket')
        local, peer = socket.socketpair()
        waiting = Event()
        revoked = Event()
        original = route.select.select
        def select_after_revoke(*args):
            waiting.set()
            return original(*args)
        with peer, patch.object(route.socket, 'create_connection',return_value=local), \
             patch.object(route.select,'select',select_after_revoke):
            with route.provider_socket(lambda: not revoked.is_set()) as path, socket.socket(socket.AF_UNIX) as client:
                client.connect(str(path/'provider.sock'))
                self.assertTrue(waiting.wait(3))
                revoked.set()
                client.sendall(b'must not reach peer')
                peer.settimeout(3)
                self.assertEqual(peer.recv(32),b'')
