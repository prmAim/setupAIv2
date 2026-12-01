"""Post-merge gate via the existing completion controller; fixture transport."""
import tempfile
import unittest
from pathlib import Path

from tools.cycle_recovery import Recovery, finish_cycle


EXPECTED = dict(repository='fixture/orbita', pr=7, head='c' * 40, base='main', goal='v1', tree='d' * 40)
MERGE_SHA = 'e' * 40


def workflow(run_id=1, workflow_id=10, **changes):
    return dict(id=run_id, workflow_id=workflow_id, path='.github/workflows/ci.yml',
        repository={'full_name': 'fixture/orbita'}, head_branch='main', head_sha=MERGE_SHA,
        event='push', run_attempt=1, status='completed', conclusion='success',
        html_url=f'https://github.com/fixture/orbita/actions/runs/{run_id}') | changes


class Transport:
    def __init__(self, runs):
        self.runs = runs
        self.requests = []

    def __call__(self, path):
        self.requests.append(path)
        if '?' in path:
            return dict(total_count=len(self.runs), workflow_runs=self.runs)
        run_id = int(path.rsplit('/', 1)[-1])
        return next(row for row in self.runs if row['id'] == run_id)


class MergeRemote:
    calls = 0
    merged = False

    def observe(self, expected):
        return EXPECTED | dict(merged=self.merged, merge_commit=MERGE_SHA if self.merged else None)

    def merge(self, expected):
        self.calls += 1
        self.merged = True
        raise ConnectionError('lost response')


class MainCITests(unittest.TestCase):
    def test_untrusted_diagnostics_do_not_enter_checkpoint(self):
        from tools.cycle_ci import MainCI
        def broken(path):
            raise ValueError('private transport payload')
        with tempfile.TemporaryDirectory() as tmp:
            ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, broken)
            result = finish_cycle(Recovery(Path(tmp) / 'state.sqlite'), 'run', EXPECTED,
                MergeRemote(), lambda _: True, [], budget=1, ci=ci, now=10)
            self.assertEqual(result['stop_reason'], 'ci_observation_failed')
            self.assertNotIn('private', str(result))

    def test_stale_attempt_after_restart_cannot_restore_green(self):
        from tools.cycle_ci import MainCI
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = MergeRemote()
            transport = Transport([workflow(run_attempt=2, status='queued', conclusion=None)])
            ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, transport)
            first = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [], budget=1, ci=ci, now=10)
            self.assertEqual(first['next_action'], 'wait_main_ci')
            transport.runs = [workflow()]
            result = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [], budget=1, ci=ci, now=20)
            self.assertEqual(result['stop_reason'], 'ci_attempt_regressed')
            self.assertEqual(result['main_ci']['runs'][0]['run_attempt'], 2)

    def test_invalid_wait_policy_cannot_create_unbounded_wait(self):
        from tools.cycle_ci import MainCI
        for timeout in (float('inf'), float('nan'), -1, 0):
            with self.subTest(timeout=timeout), tempfile.TemporaryDirectory() as tmp:
                remote = MergeRemote()
                ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Transport([workflow()]))
                result = finish_cycle(Recovery(Path(tmp) / 'state.sqlite'), 'run', EXPECTED,
                    remote, lambda _: True, [], budget=1, ci=ci, now=10, timeout=timeout)
                self.assertEqual(result['stop_reason'], 'invalid_ci_deadline')
                self.assertEqual(remote.calls, 0)

    def test_invalid_ci_observations_persist_stop_without_next_task(self):
        from tools.cycle_ci import MainCI
        cases = [([], 'ci_missing'), ([workflow(), workflow(2)], 'ci_ambiguous')]
        for conclusion in ('failure', 'skipped', 'cancelled', 'timed_out', 'neutral', 'action_required'):
            cases.append(([workflow(conclusion=conclusion)], 'ci_not_successful'))
        for changes in (dict(event='pull_request'), dict(head_sha='f' * 40), dict(head_branch='other'),
                        dict(repository={'full_name': 'other/repo'}), dict(run_attempt=0),
                        dict(path='.github/workflows/impostor.yml')):
            cases.append(([workflow(**changes)], 'ci_binding_changed'))
        for runs, reason in cases:
            with self.subTest(reason=reason, runs=runs), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'state.sqlite'
                ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Transport(runs))
                result = finish_cycle(Recovery(path), 'run', EXPECTED, MergeRemote(), lambda _: True,
                                      [], budget=1, ci=ci, now=10)
                self.assertEqual(result['next_action'], 'stop')
                self.assertEqual(result['stop_reason'], reason)
                self.assertEqual(Recovery(path).progress('run'), result)
                self.assertNotIn('task', result)

    def test_rerun_current_attempt_overrides_stale_success(self):
        from tools.cycle_ci import MainCI
        class Rerun(Transport):
            def __call__(self, path):
                if '?' in path:
                    return super().__call__(path)
                return workflow(run_attempt=2, status='queued', conclusion=None)
        with tempfile.TemporaryDirectory() as tmp:
            ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Rerun([workflow()]))
            result = finish_cycle(Recovery(Path(tmp) / 'state.sqlite'), 'run', EXPECTED,
                MergeRemote(), lambda _: True, [], budget=1, ci=ci, now=10)
            self.assertEqual(result['next_action'], 'wait_main_ci')
            self.assertEqual(result['main_ci']['runs'][0]['run_attempt'], 2)

    def test_malformed_current_run_is_diagnostic_not_uncaught(self):
        from tools.cycle_ci import MainCI
        class Broken(Transport):
            def __call__(self, path):
                if '?' in path:
                    return super().__call__(path)
                return workflow(repository=None)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Broken([workflow()]))
            result = finish_cycle(Recovery(path), 'run', EXPECTED, MergeRemote(), lambda _: True,
                                  [], budget=1, ci=ci, now=10)
            self.assertEqual(result['stop_reason'], 'ci_binding_changed')
            self.assertEqual(Recovery(path).progress('run'), result)

    def test_wait_survives_restart_and_keeps_original_deadline(self):
        from tools.cycle_ci import MainCI
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = MergeRemote()
            ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'},
                        Transport([workflow(status='in_progress', conclusion=None)]))
            first = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [],
                                 budget=1, ci=ci, now=10, timeout=30)
            self.assertEqual(first['next_action'], 'wait_main_ci')
            self.assertEqual(first['ci_deadline'], 40)
            second = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [],
                                  budget=1, ci=ci, now=41, timeout=300)
            self.assertEqual(second['stop_reason'], 'ci_deadline_exceeded')
            self.assertEqual(second['ci_deadline'], 40)
            self.assertEqual(remote.calls, 1)
            ci.request.runs[0] = workflow()
            third = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [],
                                 budget=1, ci=ci, now=42, timeout=300)
            self.assertEqual(third['stop_reason'], 'ci_deadline_exceeded')

    def test_exact_merge_ci_prepares_criteria_without_selecting_next(self):
        from tools.cycle_ci import MainCI
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            remote = MergeRemote()
            transport = Transport([workflow()])
            ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, transport)
            first = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [],
                                 budget=1, ci=ci, now=10, timeout=30)
            self.assertEqual(first['next_action'], 'reconcile_criteria')
            self.assertEqual(first['merge_commit'], MERGE_SHA)
            self.assertEqual(first['main_ci']['runs'][0]['run_attempt'], 1)
            self.assertIn('head_sha=' + MERGE_SHA, transport.requests[0])
            second = finish_cycle(Recovery(path), 'run', EXPECTED, remote, lambda _: True, [],
                                  budget=1, ci=ci, now=20, timeout=30)
            self.assertEqual(second, first)
            self.assertEqual(remote.calls, 1)
            self.assertNotIn('task', second)

    def test_merge_without_ci_cannot_select_next(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            remote = MergeRemote()
            candidate = dict(repository='fixture/orbita', issue_number=2, ready=True)
            result = finish_cycle(recovery, 'run', EXPECTED, remote, lambda _: True, [candidate], budget=1)
            self.assertEqual(result['stop_reason'], 'main_ci_required')
            self.assertEqual(result['merge_commit'], MERGE_SHA)
            self.assertNotIn('task', result)
            self.assertEqual(remote.calls, 1)


if __name__ == '__main__':
    unittest.main()
