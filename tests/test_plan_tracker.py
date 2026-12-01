import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.check_plan_tracker import main


ROOT = Path(__file__).resolve().parents[1]


class PlanTrackerTests(unittest.TestCase):
    def run_check(self, entries, snapshot=None):
        with tempfile.TemporaryDirectory() as folder:
            plan = Path(folder) / 'plan.md'
            plan.write_text('```tracker-plan\n' + json.dumps(entries) + '\n```', encoding='utf-8')
            command = [sys.executable, str(ROOT / 'tools/check_plan_tracker.py'), '--plan', str(plan)]
            if snapshot is not None:
                data = Path(folder) / 'snapshot.json'
                data.write_text(json.dumps(snapshot), encoding='utf-8')
                command += ['--snapshot', str(data)]
            return subprocess.run(command, capture_output=True, text=True, timeout=15)

    def test_superseded_requires_known_successor(self):
        result = self.run_check([{'number': 30, 'kind': 'issue', 'role': 'superseded', 'successors': []}])
        self.assertEqual(result.returncode, 1)
        self.assertIn('successor', result.stdout)

    def test_closed_next_task_is_a_mismatch(self):
        entries = [{'number': 49, 'kind': 'issue', 'role': 'next', 'successors': []}]
        snapshot = {'repository': 'prmAim/setupAIv2', 'items': [
            {'number': 49, 'kind': 'issue', 'state': 'CLOSED', 'stateReason': 'COMPLETED'}]}
        result = self.run_check(entries, snapshot)
        self.assertEqual(result.returncode, 1)
        self.assertIn('#49', result.stdout)

    def test_unavailable_tracker_is_not_success(self):
        entries = [{'number': 49, 'kind': 'issue', 'role': 'next', 'successors': []}]
        result = self.run_check(entries, {'repository': 'prmAim/setupAIv2', 'items': []})
        self.assertEqual(result.returncode, 2)
        self.assertIn('NOT_VERIFIED', result.stdout)

    def test_replacement_cycle_is_rejected(self):
        result = self.run_check([
            {'number': 30, 'kind': 'issue', 'role': 'superseded', 'successors': [31]},
            {'number': 31, 'kind': 'issue', 'role': 'superseded', 'successors': [30]}])
        self.assertEqual(result.returncode, 1)

    def test_offline_and_snapshot_pass_are_explicitly_limited(self):
        entries = [{'number': 49, 'kind': 'issue', 'role': 'next', 'successors': []}]
        self.assertIn('tracker NOT_RUN', self.run_check(entries).stdout)
        result = self.run_check(entries, {'repository': 'prmAim/setupAIv2', 'items': [
            {'number': 49, 'kind': 'issue', 'state': 'OPEN', 'stateReason': ''}]})
        self.assertEqual(result.returncode, 0)
        self.assertIn('snapshot only', result.stdout)

    def test_superseded_is_not_completed_and_pr_must_not_be_merged(self):
        for kind, state, reason in [('issue', 'CLOSED', 'COMPLETED'), ('pr', 'MERGED', None)]:
            entries = [{'number': 35, 'kind': kind, 'role': 'superseded', 'successors': [49]},
                       {'number': 49, 'kind': 'issue', 'role': 'next', 'successors': []}]
            result = self.run_check(entries, {'repository': 'prmAim/setupAIv2', 'items': [
                {'number': 35, 'kind': kind, 'state': state, 'stateReason': reason},
                {'number': 49, 'kind': 'issue', 'state': 'OPEN', 'stateReason': None}]})
            self.assertEqual(result.returncode, 1)

    def test_malformed_and_wrong_repository_snapshots_are_not_verified(self):
        entries = [{'number': 49, 'kind': 'issue', 'role': 'next', 'successors': []}]
        for snapshot in [[], {'repository': 'other/repo', 'items': []},
                         {'repository': 'prmAim/setupAIv2', 'items': [None]}]:
            with self.subTest(snapshot=snapshot):
                self.assertEqual(self.run_check(entries, snapshot).returncode, 2)

    def test_github_unavailable_stops_without_reporting_success(self):
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        with patch.object(sys, 'argv', ['check', '--github']), redirect_stdout(output):
            with patch('subprocess.run', side_effect=FileNotFoundError('secret must not appear')):
                self.assertEqual(main(), 2)
        self.assertIn('NOT_VERIFIED', output.getvalue())
        self.assertNotIn('secret', output.getvalue())


if __name__ == '__main__':
    unittest.main()
