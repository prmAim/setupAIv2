"""Next-work admission and reconciliation at the shared controller boundary."""
from pathlib import Path
import tempfile
import unittest

from tools.cycle_recovery import Recovery, dispatch_next, fingerprint
from tests.test_cycle_closeout import complete, IssueRemote, EVIDENCE
import copy


class Receiver:
    def __init__(self):
        self.receipts = {}
        self.requests = []

    def observe(self, operation):
        return self.receipts.get(operation)

    def deliver(self, operation, task):
        self.requests.append((operation, task))
        if operation in self.receipts:
            raise AssertionError('duplicate delivery')
        self.receipts[operation] = fingerprint(task)


class NextWorkTests(unittest.TestCase):
    def test_selector_process_failure_persists_queue_stop(self):
        from tools.cycle_next import NextWork
        def unavailable():
            raise FileNotFoundError('private executable path')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            receiver = Receiver()
            result = complete(path, IssueRemote(), next_work=NextWork(unavailable, receiver, lambda: True))
            self.assertEqual(result['stop_reason'], 'queue_observation_failed')
            self.assertEqual(Recovery(path).progress('run'), result)
            self.assertEqual(receiver.requests, [])
            self.assertNotIn('private executable', str(result))

    def test_foreign_task_cannot_be_dispatched_from_valid_closeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            progress = complete(path, IssueRemote())
            recovery = Recovery(path)
            progress.update(next_action='dispatch', task=dict(repository='other/project', issue_number=2, run_id='a' * 32))
            recovery.progress('run', progress)
            receiver = Receiver()
            result = dispatch_next(recovery, 'run', receiver, recheck=lambda: True)
            self.assertEqual(result['stop_reason'], 'assignment_unconfirmed')
            self.assertEqual(receiver.requests, [])

    def test_unknown_delivery_receipt_never_repeats_send(self):
        from tools.cycle_next import NextWork
        class Unknown(Receiver):
            def observe(self, operation):
                return None
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote, receiver = IssueRemote(), Unknown()
            work = NextWork(lambda: dict(status='selected', repo='fixture/orbita', number=2), receiver, lambda: True)
            for _ in range(2):
                result = complete(path, remote, next_work=work)
                self.assertEqual(result['stop_reason'], 'dispatch_unconfirmed')
            self.assertEqual(len(receiver.requests), 1)

    def test_two_issues_complete_with_existing_selector_and_automatic_handoff(self):
        from tools.cycle_next import NextWork
        from tools.cycle_ci import MainCI
        from tools.cycle_closeout import IssueCloseout
        from tools.cycle_recovery import finish_cycle
        from tools.select_issue import select
        from tests.test_selection import timeline, application
        from tests.test_cycle_closeout import GOAL, EXPECTED
        from tests.test_cycle_ci import Transport, workflow
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            first, second = IssueRemote(), IssueRemote()
            second.issue.update(issue_number=2, main_sha='f' * 40, url='https://github.com/fixture/orbita/issues/2')
            remotes = {1: first, 2: second}
            def row(number):
                return dict(number=number, state=remotes[number].issue['state'], user=dict(type='User', id=123),
                    repository_url='https://api.github.com/repos/fixture/orbita', labels=[dict(name='ready-for-agent', node_id='label-A')],
                    assignees=[], body='', issue_dependencies_summary=dict(total_blocked_by=int(number == 2),
                    blocked_by=int(number == 2 and first.issue['state'] == 'open')))
            def github(args):
                if args[0] == 'graphql':
                    return timeline(int(args[-1].split('=')[1]), [[application()]])
                endpoint = args[-1]
                if '/issues?' in endpoint:
                    return [[row(n) for n in remotes if remotes[n].issue['state'] == 'open']]
                if '/blocked_by?' in endpoint:
                    return [[row(1)]]
                if '/comments?' in endpoint:
                    return [[]]
                raise AssertionError(endpoint)
            profile = dict(version=2, repo='fixture/orbita', base='main', order='number_ascending',
                           trusted_user_ids=[123], required_skills=[], required_mcp=[])
            selector = lambda: select(['fixture'], {'fixture': profile}, github)
            outcomes = []
            class Executor(Receiver):
                def deliver(self, operation, task):
                    super().deliver(operation, task)
                    goal = GOAL | dict(issue_number=task['issue_number'])
                    expected = EXPECTED | dict(issue_number=2, goal=fingerprint(goal), pr=8)
                    class Merged:
                        def observe(self, supplied):
                            return expected | dict(merged=True, merge_commit='f' * 40)
                    evidence = {k: v | dict(sha='f' * 40) for k, v in EVIDENCE.items()}
                    outcomes.append(finish_cycle(Recovery(path), task['run_id'], expected, Merged(), lambda _: True, [],
                        budget=1, now=10, ci=MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'},
                            Transport([workflow(head_sha='f' * 40)])),
                        closeout=IssueCloseout(goal, evidence, second, lambda: True, owner=123),
                        next_work=NextWork(selector, self, lambda: True)))
            receiver = Executor()
            work = NextWork(selector, receiver, lambda: True)
            result = complete(path, first, next_work=work)
            self.assertEqual(result['next_action'], 'dispatched')
            self.assertEqual(outcomes[0]['next_action'], 'no_work')
            self.assertEqual([r.issue['state'] for r in remotes.values()], ['closed', 'closed'])
            self.assertEqual([len(r.comments) for r in remotes.values()], [1, 1])
            complete(path, first, next_work=work)
            self.assertEqual(len(receiver.requests), 1)
            self.assertEqual(len(outcomes), 1)

    def test_no_work_is_distinct_from_queue_error_and_has_no_delivery(self):
        from tools.cycle_next import NextWork
        for selected, action, reason in [(dict(status='no_work'), 'no_work', 'queue_empty'),
                                         (dict(status='diagnostic'), 'stop', 'queue_observation_failed')]:
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp:
                receiver = Receiver()
                result = complete(Path(tmp) / 'state.sqlite', IssueRemote(),
                    next_work=NextWork(lambda: selected, receiver, lambda: True))
                self.assertEqual((result['next_action'], result['stop_reason']), (action, reason))
                self.assertEqual(receiver.requests, [])

    def test_no_ci_or_no_budget_blocks_even_independent_queue_read(self):
        from tools.cycle_next import NextWork
        for options in ({'ci': None}, {'budget': 0}):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmp:
                receiver = Receiver()
                def select():
                    self.fail('queue read without prior gates')
                result = complete(Path(tmp) / 'state.sqlite', IssueRemote(),
                    next_work=NextWork(select, receiver, lambda: True, allow_partial=True), **options)
                self.assertEqual(result['next_action'], 'stop')
                self.assertEqual(receiver.requests, [])

    def test_partial_policy_keeps_remainder_and_prevents_same_issue_loop(self):
        from tools.cycle_next import NextWork
        for allowed, number, expected in [(False, 2, 'partial_remaining'),
                                          (True, 1, 'next_issue_repeats_current'), (True, 2, None)]:
            with self.subTest(allowed=allowed, number=number), tempfile.TemporaryDirectory() as tmp:
                receiver, remote = Receiver(), IssueRemote()
                evidence = copy.deepcopy(EVIDENCE)
                evidence['regression'].update(met=False, remainder='remaining regression')
                result = complete(Path(tmp) / 'state.sqlite', remote, evidence,
                    next_work=NextWork(lambda: dict(status='selected', repo='fixture/orbita', number=number),
                                       receiver, lambda: True, allow_partial=allowed))
                self.assertEqual(result['stop_reason'], expected)
                self.assertEqual(remote.issue['state'], 'open')
                self.assertEqual(result['closeout']['prepared']['remaining'], {'regression': 'remaining regression'})
                self.assertEqual(len(receiver.requests), int(expected is None))

    def test_authority_revoked_during_delivery_observation_blocks_send(self):
        from tools.cycle_next import NextWork
        allowed = [True]
        class Revoked(Receiver):
            def observe(self, operation):
                allowed[0] = False
                return None
        with tempfile.TemporaryDirectory() as tmp:
            receiver = Revoked()
            result = complete(Path(tmp) / 'state.sqlite', IssueRemote(),
                next_work=NextWork(lambda: dict(status='selected', repo='fixture/orbita', number=2),
                                   receiver, lambda: allowed[0]))
            self.assertEqual(receiver.requests, [])
            self.assertEqual(result['stop_reason'], 'dispatch_not_authorized')

    def test_closeout_selects_once_and_reconciles_lost_delivery_response(self):
        from tools.cycle_next import NextWork
        class Lost(Receiver):
            def deliver(self, *args):
                super().deliver(*args)
                raise ConnectionError()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote, receiver, selections = IssueRemote(), Lost(), []
            def select():
                selections.append(1)
                return dict(status='selected', repo='fixture/orbita', number=2)
            next_work = NextWork(select, receiver, lambda: True)
            first = complete(path, remote, next_work=next_work)
            self.assertEqual(first['next_action'], 'dispatched')
            second = complete(path, remote, next_work=next_work)
            self.assertEqual(second, first)
            self.assertEqual(selections, [1])
            self.assertEqual(len(receiver.requests), 1)
            self.assertEqual(receiver.requests[0][1]['issue_number'], 2)

    def test_dispatch_marker_without_closeout_or_ci_is_not_authority(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            recovery.progress('run', dict(next_action='dispatch', task=dict(repository='fixture/orbita', issue_number=2)))
            receiver = Receiver()
            result = dispatch_next(recovery, 'run', receiver)
            self.assertEqual(result['stop_reason'], 'completion_unconfirmed')
            self.assertEqual(receiver.requests, [])


if __name__ == '__main__':
    unittest.main()
