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
