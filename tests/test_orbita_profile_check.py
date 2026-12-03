import base64
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from tools.orbita_profile_check import OrbitaCheck, broker_checks
from tools.draft_orbita import OrbitaProfile, PATHS, REGRESSION
from tools import orbita_runner
from tools.project_gate import tree_id


class ProfileCheckTests(unittest.TestCase):
    def test_changed_workspace_cannot_reuse_broker_receipt(self):
        base = dict.fromkeys(PATHS, b'old')
        modes = dict.fromkeys(PATHS, '100644')
        profile = OrbitaProfile('a'*40, tree_id(base, modes))
        candidate = dict.fromkeys(PATHS, b'new')
        snapshot = dict(head='c'*40, tree=tree_id(candidate, modes))
        broker = Mock(return_value={})
        check = OrbitaCheck(profile, base, modes, lambda: candidate,
                            Mock(side_effect=[snapshot, snapshot | dict(head='d'*40)]), broker)
        with self.assertRaisesRegex(ValueError, 'candidate_changed'):
            check(deadline=Mock())
        broker.assert_called_once()

    def test_each_stage_receives_original_deadline_and_exact_two_edits(self):
        base = dict.fromkeys(PATHS, b'old')
        candidate = dict.fromkeys(PATHS, b'new')
        modes = dict.fromkeys(PATHS, '100644')
        tree = tree_id(candidate, modes)
        profile = OrbitaProfile('a'*40, tree_id(base, modes))
        fixture = Path(__file__).resolve().parents[1] / 'docs/validation/orbita-ci-watcher-full-20261202.json'
        receipts = json.loads(fixture.read_bytes())['evidence']
        deadline = Mock()
        edits = json.loads(profile.pack(base, candidate, modes, tree))
        with patch.object(orbita_runner, 'CI_WATCHER_TREE', tree), patch.object(orbita_runner, 'run',
                side_effect=[receipts[k] | dict(tree=tree) for k in ('regression', 'build')]) as runner, patch(
                'tools.verify_orbita_postgres.verify', return_value=receipts['full']) as postgres:
            broker_checks(profile, base, modes, tree, edits, deadline=deadline)
        self.assertEqual([call.kwargs for call in runner.call_args_list], [
            dict(commands=REGRESSION, deadline=deadline), dict(commands=orbita_runner.COMMANDS[:-1], deadline=deadline)])
        for call in runner.call_args_list:
            self.assertEqual(call.args, (candidate, modes, profile.image))
        postgres.assert_called_once_with(dict(modes=modes, files={
            path: base64.b64encode(data).decode('ascii') for path, data in candidate.items()}), deadline=deadline)

    def test_expired_deadline_stops_before_baseline_runner(self):
        deadline = Mock()
        deadline.timeout.side_effect = TimeoutError()
        with patch.object(orbita_runner, 'run') as runner, self.assertRaises(TimeoutError):
            broker_checks(None, {}, {}, '', None, deadline=deadline)
        runner.assert_not_called()
