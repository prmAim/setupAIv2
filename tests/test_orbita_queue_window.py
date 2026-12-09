"""Packet budgets with a durable store and controlled clock; no live transports."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.cycle_recovery import Recovery
from tools import orbita_pilot_worker as pilot
from tools import orbita_operator_launch as launcher
from tools.orbita_queue_window import QueueWindow
from test_orbita_queue_packet import fixture_packet


class QueueBudgetTests(unittest.TestCase):
    def test_legacy_pilot_uses_current_default_but_pair_keeps_pinned_limit(self):
        legacy = pilot.PilotWindow(self.recovery, 'a' * 32)
        legacy.start()
        self.pair_policy()
        self.tick += 1
        with patch.object(pilot, 'RUN_SECONDS', 1):
            with self.assertRaisesRegex(pilot.PilotStop, 'pilot_deadline_exceeded'):
                legacy.remaining()
            self.assertEqual(self.window.remaining(), 5399)

    def pair_policy(self):
        from tools.orbita_operator_packet import pair_packet_for
        self.packet = pair_packet_for(self.packet, source_digest='c' * 64)
        self.window = self.open()
        self.window.start()

    def test_pair_policy_caps_second_window_without_carryover(self):
        self.pair_policy()
        self.tick += 10
        self.complete_first()
        second = self.open(1)
        second.start()
        self.assertEqual(second.remaining(), 5400)
        self.tick += 5399
        self.assertEqual(self.open(1).remaining(), 1)
        self.tick += 1
        with self.assertRaisesRegex(pilot.PilotStop, 'pilot_deadline_exceeded'):
            self.open(1).remaining()

    def test_pair_policy_total_deadline_includes_gap_and_restart(self):
        self.pair_policy()
        self.complete_first()
        self.tick += 10000
        second = self.open(1)
        second.start()
        self.assertEqual(second.remaining(), 800)
        self.tick += 799
        self.assertEqual(self.open(1).remaining(), 1)
        self.tick += 1
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_deadline_exceeded'):
            self.open(1).remaining()

    def test_pair_policy_pr_and_main_ci_share_original_1800_seconds(self):
        self.pair_policy()
        self.window.begin_ci('pr', 'head')
        self.tick += 1200
        self.open().observe('pr', 'head', lambda: True, bool)
        self.tick += 100
        self.open().begin_ci('main', 'merge')
        self.tick += 599
        self.assertEqual(self.open().remaining(), 1)
        self.tick += 1
        with self.assertRaisesRegex(pilot.PilotStop, 'ci_deadline_exceeded'):
            self.open().observe('main', 'merge', lambda: True, bool)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.recovery = Recovery(Path(self.tmp.name) / 'window.sqlite')
        self.packet = fixture_packet()
        self.tick, self.boot = 100, 'boot'
        for name, callback in [('_now', lambda: self.tick), ('_clock_id', lambda: self.boot)]:
            patcher = patch.object(pilot, name, callback)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = self.open()

    def open(self, index=0, packet=None):
        packet = packet or self.packet
        return QueueWindow(Recovery(self.recovery.path), packet, packet['tasks'][index]['run'],
                           repository=packet['repository'])

    def complete_first(self):
        first, second = self.packet['tasks']
        repo, sha = self.packet['repository'], 'e' * 40
        task = dict(repository=repo, issue_number=21, run_id=second['run'], ready=True)
        previous = dict(binding=dict(expected=dict(repository=repo, issue_number=20, base='main')),
            merge='merged', merge_commit=sha, next_action='dispatched', task=task,
            main_ci=dict(status='success', runs=[dict(head_sha=sha, event='push', head_branch='main',
                status='completed', conclusion='success')]),
            closeout=dict(complete=True, receipts=dict(criteria={}, comment={}, close={}),
                readback=dict(repository=repo, issue_number=20, main_sha=sha, state='closed', state_reason='completed')))
        self.recovery.progress(first['run'], previous)
        self.recovery.next_task(first['run'], repo, [task], merged=True)

    def test_restart_does_not_restart_task_or_total_window(self):
        self.window.start()
        original = self.recovery.progress(self.window.key)
        self.tick += 3599
        reopened = self.open()
        reopened.start()
        self.assertEqual(reopened.remaining(), 1)
        self.assertEqual(reopened.runner_deadline().expires, 3700)
        self.assertEqual(self.recovery.progress(self.window.key), original)
        self.tick += 1
        with self.assertRaisesRegex(pilot.PilotStop, 'pilot_deadline_exceeded'):
            reopened.remaining()
        self.assertEqual(self.recovery.progress(self.window.key + ':stop')['reason'], 'pilot_deadline_exceeded')

    def test_report_readback_preserves_recorded_stop_before_reconstruction(self):
        from tools.verify_profile_queue import read_report
        self.window.start()
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_deadline_exceeded'):
            self.window.stop('queue_deadline_exceeded')
        before = self.recovery.path.read_bytes()
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_deadline_exceeded'):
            read_report(self.recovery, self.packet['repository'], self.window.run, self.packet)
        self.assertEqual(self.recovery.path.read_bytes(), before)

    def test_ci_pr_and_main_share_allowance_across_restart_and_lost_response(self):
        self.window.start()
        self.window.begin_ci('pr', 'head')
        self.tick += 1200
        self.open().observe('pr', 'head', lambda: True, bool)
        self.tick += 100
        self.open().begin_ci('main')
        self.tick += 600
        with self.assertRaisesRegex(pilot.PilotStop, 'ci_deadline_exceeded'):
            self.open().observe('main', 'merge', lambda: True, bool)
        self.assertIsNotNone(self.recovery.progress(self.window.task.key + ':ci')['since'])

    def test_boot_change_and_suspended_time_stop_before_work(self):
        self.window.start()
        self.boot = 'reboot'
        with self.assertRaisesRegex(pilot.PilotStop, 'clock_unconfirmed'):
            self.open().start()
        self.boot = 'boot'
        with self.assertRaisesRegex(pilot.PilotStop, 'clock_unconfirmed'):
            self.open().remaining()

    def test_three_implementation_calls_survive_restart_fourth_is_refused(self):
        self.window.start()
        for _ in range(3):
            self.open().before_role('implement')
        with self.assertRaisesRegex(pilot.PilotStop, 'repair_budget_exhausted'):
            self.open().before_role('implement')

    def test_second_task_requires_confirmed_closeout(self):
        self.window.start()
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_predecessor_unconfirmed'):
            self.open(1).start()
        self.assertIsNone(self.recovery.progress('orbita-window:' + self.packet['tasks'][1]['run']))

    def test_unused_task_budget_is_not_transferred_and_total_caps_handoff_delay(self):
        self.window.start()
        self.tick += 10
        self.complete_first()
        second = self.open(1)
        second.start()
        self.assertEqual(second.remaining(), 3600)
        self.tick += 3599
        self.assertEqual(second.remaining(), 1)

    def test_total_deadline_includes_time_between_tasks(self):
        self.window.start()
        self.complete_first()
        self.tick += 7000
        second = self.open(1)
        second.start()
        self.assertEqual(second.remaining(), 200)
        self.tick += 200
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_deadline_exceeded'):
            second.remaining()

    def test_packet_replacement_does_not_inherit_existing_budget(self):
        self.window.start()
        changed = self.packet | dict(operator_commit='b' * 40)
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_packet_changed'):
            self.open(packet=changed).start()

    def test_third_task_is_rejected_before_assignment_or_dispatch(self):
        self.window.start()
        self.complete_first()
        second = self.open(1)
        second.start()
        with self.assertRaisesRegex(pilot.PilotStop, 'queue_task_limit'):
            second.selection(dict(status='selected', repo=self.packet['repository'], number=22))
        self.assertIsNone(self.recovery.handoff(second.run))

    def test_live_launch_stops_before_host_dependencies(self):
        with patch('tools.orbita_operator_packet.local_revision', return_value=self.packet['operator_commit']), \
                patch.object(launcher.subprocess, 'check_output') as docker, \
                self.assertRaisesRegex(pilot.PilotStop, 'queue_live_disabled'):
            launcher.launch_queue(SimpleNamespace(), self.packet)
        docker.assert_not_called()

    def test_host_offline_launch_has_no_secrets_socket_or_network_and_cleans_timeout(self):
        self.assert_offline_launch('rehearse-completion-host', 'rehearse-completion', 'no-changes')

    def test_pair_host_launch_preserves_isolation_and_scenario(self):
        self.assert_offline_launch('rehearse-pair-host', 'rehearse-pair', 'merge-unchanged')

    def assert_offline_launch(self, action, worker, scenario):
        root = Path(self.tmp.name)
        args = SimpleNamespace(root=root / 'state', action=action, scenario=scenario)
        @contextmanager
        def archive(*a, **kw):
            yield root
        observed = []
        def output(command, **kw):
            observed.append(command)
            return self.packet['runtime_image'] if 'inspect' in command else 'c' * 64
        with patch('tools.orbita_operator_packet.local_revision', return_value=self.packet['operator_commit']), \
                patch.object(launcher.sys, 'platform', 'linux'), patch.object(launcher, 'locked', archive), \
                patch.object(launcher, 'queue_user', return_value='1000:1000', create=True), \
                patch.object(launcher, 'archived_worker_source', archive), \
                patch.object(launcher, 'reconcile_worker'), \
                patch.object(launcher.subprocess, 'check_output', side_effect=output), \
                patch.object(launcher.subprocess, 'run', side_effect=[subprocess.TimeoutExpired('docker', 1), None]) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                launcher.launch_queue(args, self.packet, offline=True)
        create = observed[-1]
        self.assertIn(worker, create)
        self.assertEqual(create[-2:], ['--scenario', scenario])
        self.assertIn('--network=none', create)
        self.assertIn('--read-only', create)
        self.assertIn('--user=1000:1000', create)
        mounts = [create[i + 1] for i, arg in enumerate(create) if arg == '--mount']
        self.assertTrue(all('type=bind' in item for item in mounts))
        self.assertTrue(all(item.endswith(',readonly') for item in mounts if 'target=/state' not in item))
        self.assertFalse(any('docker.sock' in item or '/run/codex' in item or 'secret' in item for item in mounts))
        self.assertEqual(run.call_args.args[0][-3:], ['rm', '-f', 'c' * 64])

    def test_offline_worker_uses_nonroot_journal_owner(self):
        state = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=1000))
        with patch.object(launcher.os, 'getuid', return_value=1000, create=True), \
                patch.object(launcher.os, 'getgid', return_value=1000, create=True):
            self.assertEqual(launcher.queue_user(state), '1000:1000')
        for uid, gid in [(0, 0), (1001, 1000), (1000, 0)]:
            with patch.object(launcher.os, 'getuid', return_value=uid, create=True), \
                    patch.object(launcher.os, 'getgid', return_value=gid, create=True), \
                    self.assertRaisesRegex(pilot.PilotStop, 'queue_owner_unconfirmed'):
                launcher.queue_user(state)


if __name__ == '__main__':
    unittest.main()
