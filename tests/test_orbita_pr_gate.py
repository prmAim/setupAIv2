import unittest
from copy import deepcopy

from tools.orbita_pr_gate import required_ci, admission


class OrbitaGateTests(unittest.TestCase):
    head = 'a' * 40

    def rows(self):
        return [dict(name=name, app={'id': 15368}, head_sha=self.head, conclusion='success',
                     status='completed') for name in ('checks', 'verify', 'scope / scope', 'scope / scope')]

    def test_all_current_results_including_both_scope_jobs(self):
        rows = self.rows()
        self.assertTrue(required_ci(self.head, dict(total_count=4, check_runs=rows)))
        for key, value in [('conclusion', 'failure'), ('status', 'in_progress'), ('head_sha', 'b'*40),
                           ('app', {'id': 0})]:
            changed = deepcopy(rows)
            changed[-1][key] = value
            self.assertFalse(required_ci(self.head, dict(total_count=4, check_runs=changed)))
        self.assertFalse(required_ci(self.head, dict(total_count=5, check_runs=rows)))
        self.assertFalse(required_ci(self.head, dict(total_count=3, check_runs=rows[1:])))

    def test_github_decision_is_separate_from_role(self):
        pr = dict(reviewDecision=None, isDraft=False, mergeable='MERGEABLE', mergeStateStatus='CLEAN', state='OPEN')
        self.assertEqual(admission(pr, 'WRITE'), 'ready')
        for key, value in [('reviewDecision', 'REVIEW_REQUIRED'), ('reviewDecision', 'CHANGES_REQUESTED'),
                           ('isDraft', True), ('mergeStateStatus', 'BLOCKED'), ('mergeable', 'UNKNOWN')]:
            self.assertNotEqual(admission(pr | {key: value}, 'ADMIN'), 'ready')
        self.assertNotEqual(admission(pr, 'READ'), 'ready')
        del pr['reviewDecision']
        self.assertNotEqual(admission(pr, 'ADMIN'), 'ready')
