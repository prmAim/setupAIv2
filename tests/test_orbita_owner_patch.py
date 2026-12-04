from pathlib import Path
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.cycle_recovery import Recovery
from tools.verify_orbita_owner_patch import TARGET, checkpoint_copy, history_digest, runner_once


class OwnerRunnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'copy.sqlite'
        self.calls = []

    def runner(self, tree):
        self.calls.append(tree)
        return {'passed': True}

    def test_restart_after_receipt_reads_result(self):
        result = runner_once(Recovery(self.path), TARGET, self.runner)
        self.assertEqual(result, {'passed': True})
        self.assertEqual(runner_once(Recovery(self.path), TARGET, self.runner), result)
        self.assertEqual(self.calls, [TARGET])

    def test_lost_runner_result_stops_on_restart(self):
        def crash(tree):
            self.calls.append(tree)
            raise SystemExit

        with self.assertRaises(SystemExit):
            runner_once(Recovery(self.path), TARGET, crash)
        with self.assertRaisesRegex(ValueError, 'runner_unconfirmed'):
            runner_once(Recovery(self.path), TARGET, self.runner)
        self.assertEqual(self.calls, [TARGET])

    def test_wrong_tree_stops_before_reservation(self):
        with self.assertRaisesRegex(ValueError, 'tree'):
            runner_once(Recovery(self.path), '0' * 40, self.runner)
        self.assertEqual(self.calls, [])
        self.assertTrue(runner_once(Recovery(self.path), TARGET, self.runner)['passed'])

    def test_restart_on_same_copy_preserves_source_and_detects_history_changes(self):
        source = self.path.parent / 'state/window.sqlite'
        source.parent.mkdir()
        original = Recovery(source)
        original.progress('claim', {'id': 17})
        original.reserve_effect('implement:2', 'started')
        with closing(sqlite3.connect(source)) as db:
            digest = history_digest(db, copy=False)
        with patch('tools.verify_orbita_owner_patch.HISTORY', digest):
            replay = self.path.parent / 'offline'
            first = checkpoint_copy(source, replay)
            restarted = checkpoint_copy(source, replay)
            runner_once(restarted, TARGET, self.runner)
            runner_once(checkpoint_copy(source, replay), TARGET, self.runner)
            self.assertEqual(self.calls, [TARGET])
            first.progress('claim', {'id': 18})
            with self.assertRaisesRegex(ValueError, 'history changed'):
                checkpoint_copy(source, replay)
            self.assertEqual(original.progress('claim'), {'id': 17})
            with closing(sqlite3.connect(source)) as db:
                self.assertEqual(history_digest(db, copy=False), digest)
