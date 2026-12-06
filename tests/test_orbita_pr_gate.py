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

class PublishedReviewRecoveryTests(unittest.TestCase):
    def exercise_failure(self, stage, reason, failure, calls, *, artifact_head=None):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import Mock
        from tools.cycle_recovery import Recovery
        from tools.orbita_pr_gate import published_review

        profile = Mock()
        profile.pack.return_value = '{"example":"after"}'
        role = Mock()
        if stage == 'role_admission':
            role.validate_phase.side_effect = failure
        elif stage == 'role_response':
            role.execute.return_value = dict(head=artifact_head or 'a' * 40, result=failure,
                                             role='review-published', skill_digest='f' * 64)
        else:
            role.execute.side_effect = failure
        project = SimpleNamespace(draft=SimpleNamespace(profile=profile), baseline={'example': b'before'},
                                  files=dict, file_modes={}, role=role)
        expected = dict(head='a' * 40, tree='b' * 40)
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite'
            for _ in range(2):
                with self.assertRaisesRegex(PilotStop, '^' + reason + '$'):
                    published_review(project, Recovery(path), 'run', expected, {'criteria': ['criterion']}, Mock(return_value=True))
            receipt = Recovery(path).progress('run:published-review')
            self.assertEqual((receipt['stage'], receipt['reason'], receipt['head']),
                             (stage, reason, expected['head']))
            self.assertNotIn('private diagnostic', str(receipt))
            self.assertEqual(role.execute.call_count, calls)

    def test_unknown_execution_is_durable_and_never_reissued(self):
        self.exercise_failure('role_execution', 'published_review_outcome_unknown',
                              TimeoutError('private diagnostic'), 1)

    def test_provider_deadline_is_recognizable_after_restart(self):
        from tools.deerflow_engineering import CodexRequestDeadline
        self.exercise_failure('role_execution', 'codex_request_deadline',
                              CodexRequestDeadline('private diagnostic'), 1)

    def test_admission_failure_precedes_model_call(self):
        self.exercise_failure('role_admission', 'published_review_admission_unconfirmed',
                              ValueError('private diagnostic'), 0)

    def test_malformed_response_is_distinct_from_unknown_delivery(self):
        self.exercise_failure('role_response', 'review_json_invalid', 'private diagnostic', 1)

    def test_missing_fenced_or_nontext_result_is_terminal(self):
        for raw, reason in [(None, 'review_result_not_text'), ('', 'review_result_empty'),
                            ('No response generated', 'review_result_empty'), ('```json', 'review_json_fenced')]:
            with self.subTest(reason=reason, raw=raw):
                self.exercise_failure('role_response', reason, raw, 1)

    def test_artifact_from_another_head_is_terminal(self):
        self.exercise_failure('role_response', 'review_artifact_invalid', 'private diagnostic', 1,
                              artifact_head='b' * 40)

    def test_duplicate_keys_yield_safe_error_on_first_read(self):
        self.exercise_failure('role_response', 'review_json_duplicate_key',
                              '{"approved":true,"approved":false}', 1)

    def test_nonfinite_finding_stops_before_recording_a_verdict(self):
        for value in ('1e400', 'NaN'):
            with self.subTest(value=value):
                raw = '{"approved":false,"head":"' + 'a' * 40 + '","findings":[{"value":' + value + '}]}'
                self.exercise_failure('role_response', 'review_json_nonfinite', raw, 1)

    def test_worker_exit_during_role_keeps_last_stage(self):
        import os
        from pathlib import Path
        import subprocess
        import sys
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from tools.cycle_recovery import Recovery
        from tools.orbita_pr_gate import review_exact_head

        child = """
import os, sys
from unittest.mock import Mock
from tools.cycle_recovery import Recovery
from tools.orbita_pr_gate import review_exact_head
role = Mock()
role.execute.side_effect = lambda *args: os._exit(19)
review_exact_head({'head': 'sha'}, Recovery(sys.argv[1]), 'run', lambda _: True, lambda: role)
"""
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'review.sqlite'
            worker = subprocess.run([sys.executable, '-c', child, os.fspath(path)], timeout=20)
            self.assertEqual(worker.returncode, 19)
            recovery = Recovery(path)
            self.assertEqual(recovery.progress('run:published-review')['stage'], 'role_execution')
            with self.assertRaisesRegex(PilotStop, '^published_review_outcome_unknown$'):
                review_exact_head({'head': 'sha'}, recovery, 'run', self.fail, self.fail)

    def test_valid_json_without_a_verdict_is_not_rejection(self):
        self.exercise_failure('role_response', 'review_verdict_keys_invalid', '{}', 1)

    def test_invalid_verdict_fields_are_distinct_and_never_reissued(self):
        import json
        good = dict(approved=False, findings=[], head='a' * 40)
        for update, reason in [
            (dict(head='other'), 'review_verdict_head_mismatch'),
            (dict(approved='true'), 'review_verdict_approved_type'),
            (dict(findings='private diagnostic'), 'review_verdict_findings_type'),
            (dict(approved=True, findings=['private diagnostic']), 'review_verdict_conflicting_approval'),
        ]:
            with self.subTest(reason=reason):
                self.exercise_failure('role_response', reason, json.dumps(good | update), 1)

    def test_denied_authorization_creates_no_intent(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tools.cycle_recovery import Recovery, fingerprint
        from tools.orbita_pr_gate import review_exact_head

        with TemporaryDirectory() as directory:
            recovery = Recovery(Path(directory) / 'state.sqlite')
            context = {'head': 'sha'}
            with self.assertRaisesRegex(PermissionError, '^authorization_revoked$'):
                review_exact_head(context, recovery, 'run', lambda _: False, self.fail)
            self.assertFalse(recovery.effect_reserved('run:published-review', fingerprint(context)))
            self.assertIsNone(recovery.progress('run:published-review'))

    def test_completed_review_rechecks_admission_without_repeating_role(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from tools.cycle_recovery import Recovery
        from tools.orbita_pr_gate import review_exact_head

        context = dict(head='sha')
        role = Mock()
        role.execute.return_value = dict(role='review-published', head='sha', skill_digest='a' * 64,
                                         result='{"head":"sha","approved":true,"findings":[]}')
        with TemporaryDirectory() as directory:
            recovery = Recovery(Path(directory) / 'review.sqlite')
            def review():
                return review_exact_head(context, recovery, 'run', lambda _: True, lambda: role)
            self.assertTrue(review()['approved'])
            role.validate_phase.side_effect = ValueError('private diagnostic')
            with self.assertRaisesRegex(PilotStop, '^published_review_admission_unconfirmed$'):
                review()
            role.validate_phase.side_effect = None
            self.assertTrue(review()['approved'])
            role.execute.assert_called_once()

    def test_refused_model_grant_is_distinct_and_never_reissued(self):
        from tools.deerflow_engineering import ModelPermissionMissing
        self.exercise_failure('role_execution', 'orbita_model_permission_missing',
                              ModelPermissionMissing('private diagnostic'), 1)
