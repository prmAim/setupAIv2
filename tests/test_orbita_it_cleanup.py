import os
import subprocess
import unittest
from unittest.mock import patch

from tools import verify_orbita_postgres as postgres
from tools.orbita_pilot_worker import PilotStop


class ITCleanupTests(unittest.TestCase):
    def test_unreviewed_tree_cannot_acquire_an_engine(self):
        bundle = dict(files={'probe': 'dGVzdA=='}, modes={'probe': '100644'})
        with patch.object(postgres, 'docker_command') as command, self.assertRaisesRegex(ValueError, 'reviewed Orbita tree'):
            postgres.verify(bundle)
        command.assert_not_called()

    def test_network_cleanup_is_attempted_even_if_engine_removal_fails(self):
        calls = []
        deadline = object()

        def command(argv, **kwargs):
            self.assertIs(kwargs['deadline'], deadline)
            if os.name == 'posix':
                self.assertEqual(argv[:4], ['docker', '--host', 'unix:///var/run/docker.sock', '--config'])
                self.assertTrue(os.path.isdir(argv[4]))
                self.assertEqual(kwargs['env'], {'PATH': os.defpath})
                args = argv[5:]
            else:
                self.assertEqual(argv[0], 'docker')
                args = argv[1:]
            calls.append((args, kwargs.get('cleanup', False)))
            if args[:2] == ['rm', '-fv']:
                raise subprocess.CalledProcessError(1, argv)
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(postgres, 'broker_command', side_effect=command):
            with self.assertRaises(subprocess.CalledProcessError):
                with postgres.it_engine(deadline) as name:
                    raise PilotStop('pilot_deadline_exceeded')
        self.assertEqual(calls[-2:], [(['rm', '-fv', name], True),
                                      (['network', 'rm', name], True)])
