from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys
from unittest.mock import Mock, patch

from tools import orbita_operator_recovery as resume
from tools import orbita_pilot_worker as worker
from tools.cycle_recovery import Recovery, fingerprint


class SecondBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Recovery(Path(self.temp.name) / 'state.sqlite')
        self.run = resume.RUN
        self.packet = dict(repository='prmAim/orbita', owner=35400207, issue_claimed=True,
                           new_window=True, implementation_budget=2, live_authorized=True)
        self.reconcile = Mock()
        self.enterContext(patch.object(worker, '_clock_id', return_value='boot'))
        self.now = self.enterContext(patch.object(worker, '_now', return_value=10))
        self.window = worker.PilotWindow(self.db, self.run)
        self.window.start()
        self.claim = dict(repo='prmAim/orbita', number=64, owner=35400207, run_id=self.run, claim_id=resume.CLAIM_ID)
        records = {key: dict(status='completed', parameters={}, result={}) for key in
                   ['snapshot:0', 'role:plan:0', 'check:0', 'role:implement:0', 'role:implement:1', 'role:implement:2']}
        self.engineering = dict(binding={'goal':'fixture'}, records=records,
                                stop_reason='repair_budget_exhausted', next_action='stop', outcome={'next_action':'stop'})
        self.profile = dict(binding={'orbita_approval':'approved'}, claim=self.claim, next_action='stop',
                            stop_reason='repair_budget_exhausted', engineering_checkpoint=self.engineering,
                            engineering=self.engineering['outcome'], counters={})
        self.db.progress('profile:'+self.run, self.profile)
        self.db.progress('engineering:'+self.run, self.engineering)
        for key, record in records.items():
            self.db.reserve_effect('engineering:'+self.run+':'+key, fingerprint([self.engineering['binding'], record['parameters']]))
        self.db.progress('operator-launch:'+self.run, 'spent')
        self.enterContext(patch.object(resume, 'EXHAUSTED_LAUNCH', 'spent'))
        self.enterContext(patch.object(resume, 'EXHAUSTED_PROFILE', fingerprint(self.profile)))

    def bind(self, binding='second'):
        resume.bind_second_budget(self.db, self.run, binding, resume.OLD_LAUNCH, self.reconcile,
                                  window=self.window, packet=self.packet)

    def test_second_window_has_own_deadlines_and_cannot_be_renewed(self):
        old = self.db.progress(self.window.key)
        self.now.return_value = 1000
        self.bind()
        self.assertEqual(self.window.remaining(), 3600)
        self.assertEqual(self.db.progress('budget-1:'+self.window.key), old)
        self.window.begin_ci('pr', 'head')
        self.now.return_value += 30
        self.bind()
        self.assertEqual(self.window.remaining(), 1770)
        self.reconcile.assert_called_once_with('spent')
        with self.assertRaises(worker.PilotStop):
            self.bind('third')
        self.now.return_value += 3600
        with self.assertRaisesRegex(worker.PilotStop, 'pilot_deadline_exceeded'):
            self.bind()

    def test_worker_keeps_claim_and_old_attempts_across_restarts(self):
        self.bind()
        def enter():
            resume.resume_second_budget(self.db, self.run, self.packet, 'approved', self.window)
        enter()
        key = 'engineering:' + self.run
        profile_key = 'profile:' + self.run
        self.assertEqual(self.db.progress('budget-1:'+profile_key), self.profile)
        self.assertEqual(self.db.progress('budget-1:'+key), self.engineering)
        self.assertEqual(self.db.progress(profile_key)['claim'], self.claim)
        self.assertNotIn('engineering', self.db.progress(profile_key))
        active = self.db.progress(key)
        self.assertEqual(set(active['records']), {'role:plan:0', 'snapshot:0'})
        for i in range(3):
            operation = key + f':role:implement:{i}'
            self.assertFalse(self.db.reserve_effect('budget-1:' + operation, fingerprint([self.engineering['binding'], {}])))
            self.assertTrue(self.db.reserve_effect(operation, 'budget-two'))
            enter()
            self.assertFalse(self.db.reserve_effect(operation, 'budget-two'))
        self.db.progress(profile_key, self.db.progress(profile_key) | dict(stop_reason='implementation_blocked'))
        enter()
        self.assertEqual(self.db.progress(profile_key)['stop_reason'], 'implementation_blocked')

    def test_changed_clock_does_not_roll_over_budget(self):
        self.db.progress(self.window.key, dict(boot='another-boot', start=10))
        with self.assertRaisesRegex(worker.PilotStop, 'pilot_clock_unconfirmed'):
            self.bind()
        self.assertIsNone(self.db.progress('budget-2-launch:' + self.run))
        self.reconcile.assert_not_called()

    def test_replay_refuses_optimized_python_before_opening_inputs(self):
        result = subprocess.run([sys.executable, '-O', '-B', '-m', 'tools.verify_orbita_second_budget',
                                 '--state', self.temp.name, '--packet', self.temp.name],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('offline replay requires enabled assertions', result.stderr)
