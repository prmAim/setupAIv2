"""Acceptance at the durable recovery/controller boundary; no credentials."""
import tempfile
import unittest
from pathlib import Path

from tools.cycle_recovery import Recovery, finish_cycle, reconcile_merge, review_ready


class RecoveryTests(unittest.TestCase):
    def test_fresh_directory_recovers_goal_edit_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            goal = dict(repository='fixture/orbita', issue_number=1, revision='v1',
                        goal='Correct rounding', constraints=['offline'],
                        criteria=['regression passes'], decisions=['DeerFlow'])
            recovery = Recovery(root / 'state.sqlite')
            recovery.save('run', goal, {'solution.py': b'print(2)\n'},
                          {'status': 'passed'}, 'publish')
            restored = Recovery(root / 'state.sqlite').restore('run', root / 'clean')
            self.assertEqual(restored['goal'], goal)
            self.assertEqual(restored['next_action'], 'publish')
            self.assertEqual((root / 'clean/solution.py').read_bytes(), b'print(2)\n')
            self.assertEqual(restored['evidence'], {'status': 'passed'})
            self.assertFalse(recovery.validate('run', goal | {'criteria': ['different']},
                                               {'solution.py': b'print(2)\n'}))
            self.assertFalse(recovery.validate('run', goal, {'solution.py': b'print(3)\n'}))
            with self.assertRaises(ValueError):
                recovery.save('run', goal | {'revision': 'v2'}, {'solution.py': b'print(2)\n'}, {}, 'publish')

    def test_lost_merge_response_and_next_task_are_not_repeated(self):
        class Remote:
            calls = 0
            merged = False
            def observe(self, expected):
                return expected | dict(merged=self.merged, merge_commit='f' * 40 if self.merged else None)
            def merge(self, expected):
                self.calls += 1
                self.merged = True
                raise ConnectionError
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = Remote()
            expected = dict(repository='fixture/orbita', pr=7, head='c' * 40,
                            base='main', goal='goal-v1', tree='d' * 40)
            self.assertEqual(reconcile_merge(Recovery(path), 'merge-1', expected, remote, lambda _: True), 'merged')
            self.assertEqual(reconcile_merge(Recovery(path), 'merge-1', expected, remote, lambda _: True), 'merged')
            self.assertEqual(remote.calls, 1)
            candidate = dict(repository='fixture/orbita', issue_number=2, ready=True)
            self.assertEqual(Recovery(path).next_task('run', 'fixture/orbita', [candidate], merged=True), candidate)
            self.assertEqual(Recovery(path).next_task('run', 'fixture/orbita', [], merged=True), candidate)
            self.assertIsNone(Recovery(path).next_task('other', 'fixture/orbita', [candidate], merged=True))

    def test_ambiguous_merge_stops_and_stale_review_revokes_approval(self):
        class Remote:
            calls = 0
            def observe(self, expected):
                return expected | dict(merged=False)
            def merge(self, expected):
                self.calls += 1
                raise TimeoutError
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            remote = Remote()
            expected = dict(head='c' * 40)
            self.assertEqual(reconcile_merge(recovery, 'merge', expected, remote, lambda _: False), 'approval_revoked')
            self.assertEqual(remote.calls, 0)
            for _ in range(2):
                self.assertEqual(reconcile_merge(recovery, 'merge', expected, remote, lambda _: True), 'merge_unconfirmed')
            self.assertEqual(remote.calls, 1)

    def test_empty_queue_and_unconfirmed_merge_do_not_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            with self.assertRaises(ValueError):
                recovery.next_task('run', 'fixture/orbita', [], merged=False)
            self.assertIsNone(recovery.next_task('run', 'fixture/orbita', [], merged=True))
            self.assertIsNone(recovery.next_task('run', 'fixture/orbita', [
                dict(repository='fixture/orbita', issue_number=2, ready=True)], merged=True))

    def test_reviews_and_all_checks_must_match_current_head(self):
        expected = dict(repository='fixture/orbita', pr=7, head='c' * 40, tree='d' * 40)
        observed = expected | dict(draft=False, state='open', review_decision='APPROVED',
            review_head='c' * 40, independent_review=True, mergeable=True,
            checks=[dict(name='verify', head='c' * 40, status='success')])
        self.assertTrue(review_ready(expected, observed, ['verify']))
        for changed in ({'head': 'e' * 40}, {'review_head': 'e' * 40}, {'draft': True},
                        {'checks': []}, {'independent_review': False},
                        {'checks': [dict(name='verify', head='c' * 40, status='failure')]}):
            with self.subTest(changed=changed):
                self.assertFalse(review_ready(expected, observed | changed, ['verify']))

    def test_unsafe_bundle_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            for name in ('../escape', '/escape', 'C:/escape', 'a\\escape', '.git/config', '.GIT/config'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    recovery.save('run', {}, {name: b'bad'}, {}, 'publish')
            with self.assertRaises(ValueError):
                recovery.save('run', {}, {'A/x.py': b'x', 'a/y.py': b'y'}, {}, 'publish')

    def test_mode_only_change_revokes_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recovery = Recovery(root / 'state.sqlite')
            goal = dict(repository='fixture/orbita', issue_number=1, revision='v1', goal='run',
                        constraints=[], criteria=['executable'], decisions=[])
            recovery.save('run', goal, {'mvnw': b'echo test\n'}, {}, 'test', modes={'mvnw': '100755'})
            restored = recovery.restore('run', root / 'clean')
            self.assertEqual(restored['modes'], {'mvnw': '100755'})
            self.assertFalse(recovery.validate('run', goal, {'mvnw': b'echo test\n'}, modes={'mvnw': '100644'}))
            import os
            if os.name != 'nt':
                self.assertTrue((root / 'clean/mvnw').stat().st_mode & 0o111)

    def test_observation_failure_after_merge_persists_stop(self):
        class Remote:
            merged = False
            def observe(self, expected):
                if self.merged:
                    raise ConnectionError
                return expected | dict(merged=False)
            def merge(self, expected):
                self.merged = True
                raise TimeoutError
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            result = finish_cycle(Recovery(path), 'run', {'head': 'a' * 40}, Remote(), lambda _: True, [], budget=1)
            self.assertEqual(result['stop_reason'], 'merge_unconfirmed')
            self.assertEqual(Recovery(path).progress('run'), result)

    def test_exhausted_budget_stops_before_remote_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            result = finish_cycle(recovery, 'run', {}, None, None, [], budget=0)
            self.assertEqual(result, {'next_action': 'stop', 'stop_reason': 'budget_exhausted'})


if __name__ == '__main__':
    unittest.main()
