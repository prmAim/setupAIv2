"""Issue completion through the existing controller and injected remote seam."""
import copy
from pathlib import Path
import tempfile
import unittest

from tools.cycle_ci import MainCI
from tools.cycle_recovery import Recovery, finish_cycle, fingerprint
from tests.test_cycle_ci import EXPECTED as BASE_EXPECTED, MERGE_SHA, MergeRemote, Transport, workflow


GOAL = dict(repository='fixture/orbita', issue_number=1, revision='criteria-v1', criteria=['addition', 'regression'])
EXPECTED = BASE_EXPECTED | dict(goal=fingerprint(GOAL), issue_number=1)
EVIDENCE = {name: dict(met=True, sha=MERGE_SHA, urls=['https://example.invalid/check/' + name], remainder='')
            for name in GOAL['criteria']}


class IssueRemote:
    conditional_writes = True

    def __init__(self):
        self.issue = dict(repository=GOAL['repository'], issue_number=1, revision=GOAL['revision'],
            criteria=list(GOAL['criteria']), checked=[], state='open', state_reason=None,
            main_sha=MERGE_SHA, version=1, body='Owner text must survive',
            url='https://github.com/fixture/orbita/issues/1')
        self.receipts, self.requests, self.effects, self.comments = {}, [], [], []

    def read(self, goal):
        return copy.deepcopy(self.issue)

    def find(self, operation):
        return copy.deepcopy(self.receipts.get(operation))

    def report_comments(self, goal):
        return [dict(id=i, user=dict(id=123), body=body) for i, body in enumerate(self.comments, 1)]

    def apply(self, kind, operation, binding, expected, payload):
        self.requests.append(kind)
        if any(self.issue[key] != value for key, value in expected.items()):
            raise ValueError('fixture conditional write conflict')
        if operation in self.receipts:
            raise AssertionError('duplicate write')
        if kind == 'comment':
            self.comments.append(payload['body'])
        elif kind == 'close':
            self.issue.update(state='closed', state_reason='completed')
        else:
            raise AssertionError('unknown write')
        self.issue['version'] += 1
        self.effects.append(kind)
        self.receipts[operation] = dict(binding=binding, url=self.issue['url'], version=self.issue['version'])


class JournaledRemote(IssueRemote):
    conditional_writes = False
    journaled_writes = True

    def apply(self, kind, operation, binding, expected, payload):
        # No atomic compare-and-write at this transport boundary.
        super().apply(kind, operation, binding, {}, payload)


def complete(path, issue_remote, evidence=None, authorize=lambda: True, **options):
    from tools.cycle_closeout import IssueCloseout
    closeout = IssueCloseout(GOAL, EVIDENCE if evidence is None else evidence, issue_remote, authorize, owner=123)
    merge = MergeRemote()
    merge.merged = True
    merge.observe = lambda expected: EXPECTED | dict(merged=True, merge_commit=MERGE_SHA)
    ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Transport([workflow()]))
    settings = dict(budget=1, ci=ci, now=10, closeout=closeout) | options
    return finish_cycle(Recovery(path), 'run', EXPECTED, merge, lambda _: True, [], **settings)


class CloseoutTests(unittest.TestCase):
    def test_observed_manual_close_stays_stopped_even_after_reopen(self):
        class ClosedThenReopened(JournaledRemote):
            def read(self, goal):
                issue = super().read(goal)
                if self.effects == ['comment'] and not getattr(self, 'observed_close', False):
                    self.observed_close = True
                    issue.update(state='closed', state_reason='not_planned')
                return issue

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = ClosedThenReopened()
            for _ in range(2):
                self.assertEqual(complete(path, remote)['stop_reason'], 'closeout_readback_changed')
            self.assertEqual(remote.requests, ['comment'])

    def test_report_removed_at_last_authorization_prevents_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = JournaledRemote()
            after_comment = 0

            def authorize():
                nonlocal after_comment
                if remote.requests == ['comment']:
                    after_comment += 1
                    if after_comment == 2:
                        remote.comments.clear()
                return True

            result = complete(Path(tmp) / 'state.sqlite', remote, authorize=authorize)
            self.assertEqual(result['stop_reason'], 'report_unconfirmed')
            self.assertEqual(remote.issue['state'], 'open')
            self.assertEqual(remote.requests, ['comment'])

    def test_revocation_at_final_preflight_does_not_consume_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = JournaledRemote()
            path = Path(tmp) / 'state.sqlite'
            self.assertEqual(complete(path, remote, authorize=lambda: False)['stop_reason'],
                             'closeout_read_only')
            self.assertEqual(remote.requests, [])
            self.assertEqual(complete(path, remote)['next_action'], 'closeout_confirmed')
            self.assertEqual(remote.requests, ['comment', 'close'])

    def test_journaled_comment_recovers_after_process_loss_without_remote_receipt(self):
        class Crash(BaseException):
            pass

        class Journaled(JournaledRemote):
            def apply(self, kind, operation, binding, expected, payload):
                super().apply(kind, operation, binding, expected, payload)
                if kind == 'comment':
                    del self.receipts[operation]
                    raise Crash()

        with tempfile.TemporaryDirectory() as tmp:
            remote = Journaled()
            path = Path(tmp) / 'state.sqlite'
            with self.assertRaises(Crash):
                complete(path, remote)
            self.assertEqual(complete(path, remote)['next_action'], 'closeout_confirmed')
            self.assertEqual(remote.requests, ['comment', 'close'])

    def test_journaled_write_detects_owner_body_edit_during_comment(self):
        class Race(JournaledRemote):
            def apply(self, kind, operation, binding, expected, payload):
                self.issue['body'] += ' owner edit'
                super().apply(kind, operation, binding, expected, payload)

        with tempfile.TemporaryDirectory() as tmp:
            remote = Race()
            path = Path(tmp) / 'state.sqlite'
            for _ in range(2):
                self.assertEqual(complete(path, remote)['stop_reason'], 'issue_body_changed')
            self.assertEqual(remote.requests, ['comment'])
            self.assertEqual(remote.issue['state'], 'open')

    def test_existing_report_without_receipt_prevents_duplicate_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = IssueRemote()
            path = Path(tmp) / 'state.sqlite'
            prepared = complete(path, remote, authorize=lambda: False)
            remote.comments.append(prepared['closeout']['prepared']['summary'])
            result = complete(path, remote)
            self.assertEqual(remote.requests, [])
            self.assertEqual(result['stop_reason'], 'closeout_unconfirmed')

    def test_old_checkpoint_requires_review_without_writes(self):
        for completed in (False, True):
            with self.subTest(completed=completed), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'state.sqlite'
                remote = IssueRemote()
                progress = complete(path, remote)
                progress['closeout'] = dict(binding=fingerprint([GOAL, EVIDENCE]), complete=completed)
                Recovery(path).progress('run', progress)
                remote.requests.clear()
                self.assertEqual(complete(path, remote)['stop_reason'], 'closeout_binding_changed')
                self.assertEqual(remote.requests, [])

    def test_receipt_without_visible_report_never_closes(self):
        class Remote(IssueRemote):
            def apply(self, *args):
                super().apply(*args)
                self.comments.clear()
        with tempfile.TemporaryDirectory() as tmp:
            remote = Remote()
            result = complete(Path(tmp) / 'state.sqlite', remote)
            self.assertEqual(result['stop_reason'], 'report_unconfirmed')
            self.assertEqual(remote.requests, ['comment'])

    def test_owner_edits_checklist_before_close_prevents_close(self):
        class Race(IssueRemote):
            def apply(self, kind, *args):
                super().apply(kind, *args)
                if kind == 'comment':
                    self.issue['checked'].append('addition')
                    self.issue['version'] += 1
        with tempfile.TemporaryDirectory() as tmp:
            remote = Race()
            result = complete(Path(tmp) / 'state.sqlite', remote)
            self.assertEqual(result['next_action'], 'stop')
            self.assertEqual(remote.issue['state'], 'open')
            self.assertEqual(remote.requests, ['comment'])

    def test_crash_after_each_effect_recovers_without_duplicate_request(self):
        class Crash(BaseException):
            pass
        for effect in ('comment', 'close'):
            with self.subTest(effect=effect), tempfile.TemporaryDirectory() as tmp:
                class Remote(IssueRemote):
                    def apply(self, kind, *args):
                        super().apply(kind, *args)
                        if kind == effect:
                            raise Crash()
                remote = Remote()
                path = Path(tmp) / 'state.sqlite'
                with self.assertRaises(Crash):
                    complete(path, remote)
                result = complete(path, remote)
                self.assertEqual(result['next_action'], 'closeout_confirmed')
                self.assertEqual(remote.requests, ['comment', 'close'])
                self.assertEqual(remote.effects, remote.requests)

    def test_unknown_effect_never_blindly_retries(self):
        class Unknown(IssueRemote):
            def report_comments(self, goal):
                return []
            def find(self, operation):
                return None
            def apply(self, *args):
                super().apply(*args)
                raise ConnectionError()
        with tempfile.TemporaryDirectory() as tmp:
            remote = Unknown()
            path = Path(tmp) / 'state.sqlite'
            for _ in range(2):
                result = complete(path, remote)
                self.assertEqual(result['stop_reason'], 'closeout_unconfirmed')
            self.assertEqual(remote.requests, ['comment'])
            self.assertEqual(remote.effects, ['comment'])

    def test_journaled_closed_state_without_operation_receipt_is_uncertain(self):
        class LostClose(JournaledRemote):
            def apply(self, kind, operation, binding, expected, payload):
                super().apply(kind, operation, binding, expected, payload)
                if kind == 'close':
                    del self.receipts[operation]
                    raise TimeoutError()

        with tempfile.TemporaryDirectory() as tmp:
            remote = LostClose()
            path = Path(tmp) / 'state.sqlite'
            for _ in range(2):
                self.assertEqual(complete(path, remote)['next_action'], 'stop')
            self.assertEqual(remote.requests, ['comment', 'close'])

    def test_ambiguous_report_after_lost_response_blocks_close_across_restart(self):
        class Ambiguous(JournaledRemote):
            def apply(self, kind, operation, binding, expected, payload):
                super().apply(kind, operation, binding, expected, payload)
                self.comments.append(payload['body'])
                del self.receipts[operation]
                raise TimeoutError()

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = Ambiguous()
            self.assertEqual(complete(path, remote)['stop_reason'], 'report_unconfirmed')
            remote.comments.pop()
            self.assertEqual(complete(path, remote)['stop_reason'], 'report_unconfirmed')
            self.assertEqual(remote.requests, ['comment'])
            self.assertEqual(remote.issue['state'], 'open')

    def test_visible_report_reconciles_lost_response_with_saved_intent(self):
        class Lost(IssueRemote):
            def apply(self, kind, operation, *args):
                super().apply(kind, operation, *args)
                if kind == 'comment':
                    self.receipts.pop(operation)
                    raise TimeoutError()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = Lost()
            for _ in range(2):
                self.assertEqual(complete(path, remote)['next_action'], 'closeout_confirmed')
            self.assertEqual(remote.requests, ['comment', 'close'])

    def test_read_only_and_missing_concurrency_guard_preserve_prepared_summary(self):
        for allowed, guarded, reason in [(False, True, 'closeout_read_only'),
                                         (True, False, 'conditional_write_unavailable')]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                remote = IssueRemote()
                remote.conditional_writes = guarded
                result = complete(Path(tmp) / 'state.sqlite', remote, authorize=lambda: allowed)
                self.assertEqual(result['stop_reason'], reason)
                self.assertIn(MERGE_SHA, result['closeout']['prepared']['summary'])
                self.assertEqual(remote.requests, [])

    def test_concurrent_owner_edit_is_preserved_and_stops_writes(self):
        class Race(IssueRemote):
            def apply(self, *args):
                self.issue['body'] = 'Concurrent owner text'
                self.issue['version'] += 1
                super().apply(*args)
        with tempfile.TemporaryDirectory() as tmp:
            remote = Race()
            result = complete(Path(tmp) / 'state.sqlite', remote)
            self.assertEqual(result['stop_reason'], 'closeout_conflict')
            self.assertEqual(remote.issue['body'], 'Concurrent owner text')
            self.assertEqual(remote.effects, [])

    def test_manual_reopen_is_not_closed_by_old_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = IssueRemote()
            path = Path(tmp) / 'state.sqlite'
            complete(path, remote)
            remote.issue.update(state='open', state_reason='reopened', version=99)
            result = complete(path, remote)
            self.assertEqual(result['stop_reason'], 'closeout_readback_changed')
            self.assertEqual(remote.issue['state'], 'open')
            self.assertEqual(remote.requests, ['comment', 'close'])

    def test_revoked_permission_after_completion_blocks_next_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = IssueRemote()
            path = Path(tmp) / 'state.sqlite'
            complete(path, remote)
            result = complete(path, remote, authorize=lambda: False)
            self.assertEqual(result['stop_reason'], 'closeout_read_only')
            self.assertEqual(remote.requests, ['comment', 'close'])

    def test_partial_result_stays_open_with_specific_remainder(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = JournaledRemote()
            remote.issue['checked'] = ['regression']
            evidence = copy.deepcopy(EVIDENCE)
            evidence['regression'].update(met=False, remainder='Integration case still missing')
            result = complete(Path(tmp) / 'state.sqlite', remote, evidence)
            self.assertEqual(result['next_action'], 'closeout_confirmed')
            self.assertFalse(result['closeout']['complete'])
            self.assertEqual(remote.issue['state'], 'open')
            self.assertEqual(remote.requests, ['comment'])
            self.assertEqual(set(remote.issue['checked']), {'regression'})
            self.assertIn('Integration case still missing', remote.comments[0])

    def test_missing_evidence_or_shifted_main_cannot_write(self):
        for change in ('evidence', 'main', 'criteria'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                remote = IssueRemote()
                evidence = copy.deepcopy(EVIDENCE)
                if change == 'evidence':
                    del evidence['regression']
                elif change == 'main':
                    remote.issue['main_sha'] = 'f' * 40
                else:
                    remote.issue['revision'] = 'criteria-v2'
                result = complete(Path(tmp) / 'state.sqlite', remote, evidence)
                self.assertEqual(result['next_action'], 'stop')
                self.assertEqual(remote.requests, [])
                self.assertEqual(remote.issue['state'], 'open')

    def test_all_criteria_close_completed_and_readback_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = IssueRemote()
            first = complete(path, remote)
            self.assertEqual(first['next_action'], 'closeout_confirmed')
            self.assertEqual(first['closeout']['readback']['state'], 'closed')
            self.assertEqual(first['closeout']['readback']['state_reason'], 'completed')
            self.assertEqual(remote.issue['checked'], [])
            self.assertEqual(remote.issue['body'], 'Owner text must survive')
            second = complete(path, remote)
            self.assertEqual(second, first)
            self.assertEqual(remote.requests, ['comment', 'close'])
            self.assertEqual(remote.effects, remote.requests)
            self.assertEqual(len(remote.comments), 1)
            self.assertIn(MERGE_SHA, remote.comments[0])


if __name__ == '__main__':
    unittest.main()
