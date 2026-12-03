import base64
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch
from tools.orbita_profile_check import OrbitaCheck, broker_checks
from tools.draft_orbita import OrbitaProfile, PATHS, REGRESSION
from tools import orbita_runner
from tools.project_gate import tree_id


class ProfileCheckTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(time, 'CLOCK_BOOTTIME'), 'Linux broker clock')
    def test_partial_broker_request_expires_while_writer_is_open(self):
        from tools.verify_orbita_profile_check import broker_request
        read, write = os.pipe()
        with os.fdopen(read, 'rb') as reader, os.fdopen(write, 'wb', buffering=0) as writer:
            writer.write(b'{')
            with self.assertRaisesRegex(TimeoutError, 'input deadline'):
                broker_request(reader, time.clock_gettime(time.CLOCK_BOOTTIME) + 0.05)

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

    def test_new_tree_can_receive_red_but_cannot_start_privileged_it(self):
        from tools.orbita_pilot_worker import PilotStop
        base = dict.fromkeys(PATHS, b'old')
        candidate = dict.fromkeys(PATHS, b'generated')
        modes = dict.fromkeys(PATHS, '100644')
        tree = tree_id(candidate, modes)
        profile = OrbitaProfile('a'*40, tree_id(base,modes))
        edits = json.loads(profile.pack(base,candidate,modes,tree))
        fixture = Path(__file__).resolve().parents[1] / 'docs/validation/orbita-ci-watcher-full-20261202.json'
        receipts = json.loads(fixture.read_bytes())['evidence']
        failed = receipts['regression'] | dict(status='failed',tree=tree)
        with patch.object(orbita_runner,'run',side_effect=[failed,receipts['regression'] | dict(tree=tree),
                receipts['build'] | dict(tree=tree)]) as runner, patch('tools.verify_orbita_postgres.verify') as full:
            first = broker_checks(profile,base,modes,tree,edits,deadline=Mock())
            self.assertEqual(first, {'regression':failed})
            with self.assertRaisesRegex(PilotStop,'candidate_requires_it_review'):
                broker_checks(profile,base,modes,tree,edits,deadline=Mock())
            self.assertEqual(runner.call_count,3)
            full.assert_not_called()

    def test_publisher_rejects_substituted_same_tree_receipt(self):
        from tools.verify_orbita_profile_check import confirm_publication
        green = dict(tree='f'*40, evidence={'full': {'container': '1'*64}})
        with self.assertRaisesRegex(ValueError, 'publisher evidence differs'):
            confirm_publication(green, dict(tree=green['tree'], runs={'full': {'container': '2'*64}}), {})

    def test_missing_it_class_is_a_confirmed_failure_with_zero_exit(self):
        from tools.orbita_profile_check import _validate_failure
        fixture = Path(__file__).resolve().parents[1] / 'docs/validation/orbita-ci-watcher-full-20261202.json'
        full = json.loads(fixture.read_bytes())['evidence']['full']
        profile = OrbitaProfile('a'*40, 'b'*40)
        files = {'backend/src/test/java/newpkg/MissingIT.java': b''}
        report = full | dict(status='failed', missing_it_classes=['newpkg.MissingIT'])
        _validate_failure(report, profile, full['tree'], orbita_runner.COMMANDS, 'full', files)
        report['missing_it_classes'] = []
        with self.assertRaisesRegex(ValueError, 'unconfirmed IT coverage'):
            _validate_failure(report, profile, full['tree'], orbita_runner.COMMANDS, 'full', files)
        report['stages'] = [report['stages'][0] | dict(exit=False), report['stages'][1] | dict(exit=1)]
        with self.assertRaisesRegex(ValueError, 'gate stage mismatch'):
            _validate_failure(report, profile, full['tree'], orbita_runner.COMMANDS, 'full', files)
