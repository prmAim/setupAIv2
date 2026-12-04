from pathlib import Path
from contextlib import closing
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.cycle_recovery import Recovery
from tools import verify_orbita_owner_patch as verifier
from tools.draft_orbita import PATHS
from tools.project_gate import tree_id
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

    @unittest.skipUnless(sys.platform == 'linux', 'Linux broker rehearsal')
    def test_replay_applies_patch_and_rechecks_evidence_after_restart(self):
        root = self.path.parent
        state = root / 'state'
        state.mkdir()
        source = state / 'window.sqlite'
        Recovery(source).progress('operator-edits:' + verifier.RUN, dict.fromkeys(PATHS, 'old\n'))
        with closing(sqlite3.connect(source)) as db:
            digest = history_digest(db, copy=False)
        base = dict.fromkeys(PATHS, b'base\n')
        modes = dict.fromkeys(PATHS, '100644')
        patch_file = root / 'reviewed.patch'
        patch_file.write_text(''.join(f'--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-old\n+new\n' for p in PATHS))
        packet = {'owner': 17}
        target = tree_id(dict.fromkeys(PATHS, b'new\n'), modes)
        with (
            patch.multiple(verifier, HISTORY=digest, PATCH=patch_file,
                           SOURCE=tree_id(dict.fromkeys(PATHS, b'old\n'), modes),
                           TARGET=target, PACKET=verifier.fingerprint(packet)),
            patch.object(verifier, 'checked_packet', return_value=packet),
            patch.object(verifier, 'check_journal'),
            patch.object(verifier, 'load_bundle', return_value=(base, modes)),
            patch.object(verifier, 'broker_checks', return_value={'candidate_reproduction': {}}) as broker,
            patch.object(type(verifier.PROFILE), 'changed_candidate_evidence', side_effect=[True, False]),
        ):
            self.assertEqual(verifier.replay(state, root, root / 'offline'), ['candidate_reproduction'])
            with self.assertRaisesRegex(ValueError, 'evidence incomplete'):
                verifier.replay(state, root, root / 'offline')
            broker.assert_called_once()
            self.assertEqual(broker.call_args.args[3:], (target, dict.fromkeys(PATHS, 'new\n')))
            broker.return_value = {'build': {'status': 'failed'}}
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, 'runner stage failed: build'):
                    verifier.replay(state, root, root / 'failed-replay')
            self.assertEqual(broker.call_count, 2)
