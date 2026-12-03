import unittest
from copy import deepcopy

from tools.orbita_pilot_worker import PilotStop
from tools.orbita_pr_gate import required_ci, admission, approved_result, PublishedOrbitaPR


class OrbitaGateTests(unittest.TestCase):
    head = 'a' * 40

    def rows(self):
        return [dict(name=name, app={'id': 15368}, head_sha=self.head, conclusion='success',
                     status='completed', check_suite=dict(id=suite)) for name, suite in
                [('checks', 10), ('verify', 11), ('scope / scope', 10), ('scope / scope', 11)]]

    def test_all_current_results_including_both_scope_jobs(self):
        rows = self.rows()
        self.assertTrue(required_ci(self.head, dict(total_count=4, check_runs=rows)))
        for key, value in [('conclusion', 'failure'), ('status', 'in_progress'), ('head_sha', 'b'*40),
                           ('app', {'id': 0})]:
            changed = deepcopy(rows)
            changed[-1][key] = value
            self.assertFalse(required_ci(self.head, dict(total_count=4, check_runs=changed)))
        self.assertFalse(required_ci(self.head, dict(total_count=3, check_runs=rows[:-1])))
        self.assertFalse(required_ci(self.head, dict(total_count=5, check_runs=rows)))
        self.assertFalse(required_ci(self.head, dict(total_count=3, check_runs=rows[1:])))

    def test_github_decision_is_separate_from_role(self):
        pr = dict(reviewThreads=dict(nodes=[], pageInfo=dict(hasNextPage=False)), reviewDecision=None, isDraft=False, mergeable='MERGEABLE', mergeStateStatus='CLEAN', state='OPEN')
        self.assertEqual(admission(pr, 'WRITE'), 'ready')
        for decision in ('REVIEW_REQUIRED', 'CHANGES_REQUESTED'):
            with self.assertRaisesRegex(PilotStop, 'github_review_required'):
                admission(pr | dict(reviewDecision=decision), 'ADMIN')
        for key, value in [('isDraft', True), ('mergeStateStatus', 'BLOCKED'), ('mergeable', 'UNKNOWN')]:
            self.assertNotEqual(admission(pr | {key: value}, 'ADMIN'), 'ready')
        self.assertNotEqual(admission(pr, 'READ'), 'ready')
        for threads in (dict(nodes=[{'isResolved': False}], pageInfo=dict(hasNextPage=False)),
                        dict(nodes=[], pageInfo=dict(hasNextPage=True))):
            self.assertEqual(admission(pr | dict(reviewThreads=threads), 'ADMIN'), 'github_discussion_unresolved')
        del pr['reviewDecision']
        with self.assertRaisesRegex(PilotStop, 'github_review_required'):
            admission(pr, 'ADMIN')

    def test_worker_only_waits_for_bound_pending_checks(self):
        remote = PublishedOrbitaPR('offline')
        rows = self.rows()
        remote.request = lambda *args: dict(total_count=len(rows), check_runs=rows)
        rows[0].update(status='in_progress', conclusion=None)
        self.assertFalse(remote.checks(dict(head=self.head)))
        rows[0].update(status='completed', conclusion='failure')
        with self.assertRaisesRegex(PilotStop, 'pr_ci_not_successful'):
            remote.checks(dict(head=self.head))
        rows.pop(0)
        with self.assertRaisesRegex(PilotStop, 'pr_ci_unconfirmed'):
            remote.checks(dict(head=self.head))

    def test_model_decision_requires_json_boolean(self):
        for value in ('1', '1.0', '"true"', 'false'):
            self.assertFalse(approved_result('{"approved":' + value + ',"head":"sha","findings":[]}', 'sha'))
        self.assertFalse(approved_result('{"approved":true,"head":"older","findings":[]}', 'sha'))
