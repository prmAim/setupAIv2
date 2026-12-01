"""Docker CLI boundary: a manifest pin is distinct from the image config ID."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from tools.docker_gate import IMAGE, isolated


class DockerPinTests(unittest.TestCase):
    def test_manifest_is_verified_before_running_its_config_id(self):
        config = 'sha256:' + 'a' * 64
        cid = 'b' * 64
        commands = []
        def run(args, **kwargs):
            command = args[5:]
            commands.append(command)
            if command[0] == 'info':
                value = json.dumps(['name=seccomp,profile=builtin']).encode()
            elif command[:2] == ['image', 'inspect']:
                value = json.dumps([dict(Id=config, RepoDigests=['python@' + IMAGE],
                                         Os='linux', Architecture='amd64')]).encode()
            elif command[0] == 'create':
                value = cid.encode()
            elif command[:2] == ['inspect', '--format']:
                value = b'exited 0 false'
            elif command[0] == 'inspect':
                value = json.dumps([dict(Id=cid, Image=config, Platform='linux', Mounts=[],
                    Config=dict(User='65534:65534'), HostConfig=dict(Privileged=False,
                        NetworkMode='none', ReadonlyRootfs=True, CapAdd=[], Devices=[],
                        PidMode='', CapDrop=['ALL']))]).encode()
            else:
                value = b''
            return SimpleNamespace(stdout=value)
        process = MagicMock()
        process.__enter__.return_value = process
        process.stdin = io.BytesIO()
        process.stdout = io.BytesIO(b'passed\n')
        process.returncode = 0
        with patch('tools.docker_gate.subprocess.run', side_effect=run), \
                patch('tools.docker_gate.subprocess.Popen', return_value=process):
            report = isolated(Path('/docker'), 'fixture', b'payload', b'passed\n')
        self.assertIsNotNone(report)
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['inspected_image'], IMAGE)
        create = next(cmd for cmd in commands if cmd[0] == 'create')
        self.assertIn('python@' + IMAGE, create)
