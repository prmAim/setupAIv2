import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch
from tools.orbita_profile_check import OrbitaCheck, broker_checks
from tools.draft_orbita import OrbitaProfile, PATHS, REGRESSION
from tools import orbita_runner
from tools.project_gate import tree_id


class ProfileCheckTests(unittest.TestCase):
    def test_trusted_scenario_requires_normal_completion(self):
        from tools.orbita_profile_check import checked_python
        for program, expected in [('pass', 0), ('raise SystemExit(0)', 1)]:
            command = checked_python(program)[0][1]
            run = subprocess.run([sys.executable, *command[1:]], capture_output=True)
            self.assertEqual(run.returncode, expected)

    def test_candidate_green_rejects_skipped_new_regression(self):
        from tools.orbita_profile_check import ADDED_TESTS, checked_python
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'tests' / 'test_verification_tools.py'
            path.parent.mkdir()
            path.write_text('import unittest\nclass WatchCiTests(unittest.TestCase):\n'
                            '    def test_waits_for_both_and_only_announces_changes(self): pass\n'
                            '    def test_rerun(self): self.skipTest("skip")\n')
            command = checked_python(ADDED_TESTS + 'assert result.wasSuccessful()')[0][1]
            self.assertNotEqual(subprocess.run([sys.executable, *command[1:]], cwd=tmp, capture_output=True).returncode, 0)

    def test_publisher_requires_each_alternative_receipt_on_its_expected_tree(self):
        from tools.orbita_profile_check import ADDED_TEST_RED, CANDIDATE_REPRODUCTION
        fixture = Path(__file__).resolve().parents[1] / 'docs/validation/orbita-ci-watcher-full-20261202.json'
        original = json.loads(fixture.read_bytes())['evidence']
        profile = OrbitaProfile('a'*40, orbita_runner.CURRENCY_TREE)
        tree, red_tree = 'b'*40, 'c'*40
        def python_report(commands, ran_tree):
            stages = [original['regression']['stages'][0] | dict(command=list(commands[0][1]))]
            return original['regression'] | dict(tree=ran_tree, stages=stages)
        reports = dict(regression=original['regression'] | dict(tree=tree),
            build=original['build'] | dict(tree=tree), candidate_reproduction=python_report(CANDIDATE_REPRODUCTION, tree),
            added_test_red=python_report(ADDED_TEST_RED, red_tree),
            full=original['full'] | dict(tree=profile.project_tree, stages=original['full']['stages'][-1:]))
        files = ['backend/src/test/java/' + r['name'][5:-4].replace('.', '/') + '.java'
                 for r in reports['full']['stages'][0]['test_reports'] if r['kind'] == 'failsafe-reports']
        self.assertTrue(profile.publication_evidence(reports, tree, files, red_tree=red_tree))
        for name, row in reports.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                profile.publication_evidence(reports | {name: row | dict(tree='e'*40)}, tree, files, red_tree=red_tree)

    def test_regression_extension_keeps_existing_assertions_and_test_discovery(self):
        from tools.orbita_profile_check import regression_extension
        base = b'class WatchCiTests(unittest.TestCase):\n    def test_old(self):\n        assert 1\n'
        extended = base + b'    def test_rerun(self):\n        assert 2\n'
        self.assertTrue(regression_extension(base, extended))
        self.assertTrue(regression_extension(base, base.replace(b'    def test_old',
            b'    def test_rerun(self): assert 2\n    def test_old')))
        for changed in (extended.replace(b'assert 1', b'pass'), base, extended + b'load_tests = None\n',
                        extended.replace(b'test_rerun', b'test_old')):
            self.assertFalse(regression_extension(base, changed))

    def test_maven_only_it_requires_reviewed_pilot_baseline(self):
        tree = '050488877f665c69f6f7203ca1ab82fb2c72047d'
        self.assertTrue(orbita_runner.reviewed_it_run(tree, orbita_runner.COMMANDS[-1:]))
        self.assertFalse(orbita_runner.reviewed_it_run(tree, orbita_runner.COMMANDS[:-1]))
        self.assertFalse(orbita_runner.reviewed_it_run('a' * 40, orbita_runner.COMMANDS[-1:]))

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
