import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools.cycle_recovery import fingerprint
from tools.orbita_operator_recovery import recovery_packet, RUN, OLD_LAUNCH
from tools.orbita_pilot_worker import PilotStop
from tools.verify_orbita_owner_patch import TARGET


class OwnerWindowTests(unittest.TestCase):
    def test_host_resumes_only_the_two_ordered_publication_interruptions(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from tools import orbita_operator_launch as launcher
        with TemporaryDirectory() as tmp:
            args = SimpleNamespace(root=Path(tmp), state=Path(tmp), run=RUN, github_token_file=Path('fixture'))
            packet = dict(owner_tree=TARGET)
            for statuses, expected in [([75, 76, 0], 0), ([75, 124], 124), ([76, 0], 0), ([75, 75], 75)]:
                with (patch.object(launcher.sys, 'platform', 'linux'),
                      patch.object(launcher, 'locked', return_value=nullcontext()),
                      patch('tools.orbita_operator.require_current', return_value=True),
                      patch.object(launcher, 'launch_locked', side_effect=statuses) as once):
                    self.assertEqual(launcher.launch(args, packet), expected)
                    self.assertEqual(once.call_count, len(statuses))

    def test_publication_rehearsal_interrupts_only_after_successful_create(self):
        from tools.orbita_owner_window import interrupt_publication_response
        from unittest.mock import Mock
        send = Mock(side_effect=[ConnectionError(), {}, {}, {'ok': True}])
        request = interrupt_publication_response(send)
        path = 'repos/prmAim/orbita/git/refs'
        with self.assertRaises(ConnectionError):
            request('POST', path, {})
        for endpoint, code in [(path, 75), ('repos/prmAim/orbita/pulls', 76)]:
            with self.assertRaises(SystemExit) as result:
                request('POST', endpoint, {})
            self.assertEqual(result.exception.code, code)
        self.assertEqual(request('GET', path), {'ok': True})

    def test_restart_preserves_window_claim_and_ambiguous_implement(self):
        from tools.cycle_recovery import Recovery
        from tools.orbita_owner_window import bind_owner_window, resume_owner_window
        from unittest.mock import Mock
        with TemporaryDirectory() as tmp:
            store = Recovery(Path(tmp) / 'copy.sqlite')
            original = dict(binding=dict(orbita_approval='prior'), claim={'claim_id': 17},
                            engineering_checkpoint={'stop_reason': 'phase_unconfirmed'})
            store.progress('profile:' + RUN, original)
            store.progress('operator-launch:' + RUN, 'old')
            store.reserve_effect('engineering:' + RUN + ':role:implement:2', 'unknown')
            window = Mock(key='orbita-window:' + RUN)
            store.progress(window.key, {'start': 1})
            window.remaining.side_effect = [PilotStop('pilot_deadline_exceeded'), 3500, 3400, 3300]
            window.new_interval.return_value = {'start': 2}
            reconcile = Mock()
            (Path(tmp) / 'issue.md').write_bytes(b'fixture')
            packet = dict(live_authorized=True, owner_tree=TARGET, max_repairs=0, body_digest=fingerprint('fixture'))
            with (patch('tools.orbita_owner_window.check_history'),
                  patch('tools.orbita_owner_window.load_bundle', return_value=({}, {})),
                  patch('tools.orbita_owner_window.accepted_edits', return_value={'p': b'fixed'}),
                  patch('tools.orbita_owner_window.STOPPED_PROFILE', fingerprint(original))):
                with self.assertRaisesRegex(PilotStop, 'recovery_target_changed'):
                    bind_owner_window(store, packet, 'new', reconcile, window, Path(tmp), prior='relocated mount')
                with self.assertRaisesRegex(PilotStop, 'orbita_identity_changed'):
                    bind_owner_window(store, packet | dict(body_digest='stale'), 'new', reconcile,
                                      window, Path(tmp), prior=OLD_LAUNCH)
                for _ in range(2):
                    bind_owner_window(store, packet, 'new', reconcile, window, Path(tmp), prior=OLD_LAUNCH)
                    resume_owner_window(store, packet, 'approved', window)
            reconcile.assert_called_once_with('old')
            window.new_interval.assert_called_once()
            self.assertEqual(store.progress('budget-2:' + window.key), {'start': 1})
            self.assertEqual(store.progress('budget-2:profile:' + RUN), original)
            self.assertEqual(store.progress('profile:' + RUN)['claim'], original['claim'])
            self.assertTrue(store.effect_reserved('engineering:' + RUN + ':role:implement:2', 'unknown'))

    def test_owner_candidate_starts_at_check_and_stops_without_repair_on_red(self):
        from tools.deerflow_engineering import engineering_pass
        old = dict(plan=dict(role='plan', result='{"plan":{"goal":["build"]}}'),
                   red=dict(status='failure'), tree=TARGET)
        from unittest.mock import Mock
        role = Mock()
        check = Mock(return_value=dict(status='failure', tree=TARGET))
        result = engineering_pass(role, dict(criteria=['goal']), [], lambda: dict(tree=TARGET),
                                  check, max_repairs=0, owner_patch=old)
        self.assertEqual(result['stop_reason'], 'owner_candidate_failed')
        role.execute.assert_not_called()
        check.assert_called_once()

    def test_only_pinned_runner_continuation_has_zero_repairs(self):
        base = dict(issue_claimed=True, live_authorized=False, max_repairs=2,
                    setupai_commit='1d63759eb26500f3795ba6bd8f802b080adab5e9')
        with patch('tools.orbita_operator_recovery.PACKET_DIGEST', fingerprint(base)):
            packet = base | dict(owner_tree=TARGET, new_window=True, max_repairs=0)
            self.assertTrue(recovery_packet(packet, RUN))
            for delta in [dict(owner_tree='0' * 40), dict(max_repairs=2), dict(max_repairs=False),
                          dict(new_window=False), dict(implementation_budget=2), dict(issue_claimed=False)]:
                with self.assertRaises(PilotStop):
                    recovery_packet(packet | delta, RUN)
