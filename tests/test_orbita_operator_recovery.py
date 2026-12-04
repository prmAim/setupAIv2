import unittest
from tools.orbita_operator_recovery import recovery_packet, RUN
from tools.orbita_pilot_worker import PilotStop
from tools.cycle_recovery import fingerprint
from unittest.mock import patch


class PacketRecoveryTests(unittest.TestCase):
    def test_only_revision_and_grant_can_change_from_recovery_receipt(self):
        sample = dict(issue_claimed=True, setupai_commit='1d63759eb26500f3795ba6bd8f802b080adab5e9',
                      live_authorized=False, max_repairs=2)
        with patch('tools.orbita_operator_recovery.PACKET_DIGEST', fingerprint(sample)):
            self.assertTrue(recovery_packet(sample | dict(setupai_commit='f'*40,live_authorized=True), RUN))
            for changed, run in [(dict(max_repairs=3), RUN), ({}, 'f'*32)]:
                with self.assertRaises(PilotStop):
                    recovery_packet(sample | changed, run)

    def test_host_rebind_requires_original_mounts_and_unexpired_window(self):
        import io
        import tarfile
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from tools import orbita_operator_launch as launcher, orbita_operator_recovery as resume
        from tools.cycle_recovery import Recovery

        class ReachedWorkerCreate(Exception):
            pass

        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w'):
            pass
        packet = dict(issue_claimed=True, setupai_commit='f'*40, candidate_runtime_image='image', owner=42)
        old = dict(issue_claimed=False, live_authorized=False)
        def checked_output(cmd, **options):
            if 'rev-parse' in cmd:
                return packet['setupai_commit']
            if 'archive' in cmd:
                return archive.getvalue()
            if 'inspect' in cmd:
                return cmd[-1]
            if 'create' in cmd:
                raise ReachedWorkerCreate
            self.fail(f'Unexpected command {cmd}')

        with TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            root, state, secret = home/'new', home/'state', home/'key'
            root.mkdir()
            for name in ('approval.json','snapshot.json','base.json','issue.md'):
                (root/name).touch()
            state.mkdir()
            (state/'claims').mkdir()
            (state/'claims'/f'64.{RUN}.42.{resume.CLAIM_ID}').touch()
            secret.touch()
            args = SimpleNamespace(github_token_file=secret, run=RUN)
            recovery = Recovery(state/'window.sqlite')
            profile = {'stop_reason':'phase_unconfirmed'}
            recovery.progress('profile:'+RUN, profile)
            prior = fingerprint([RUN, old | dict(live_authorized=True), str(home/'packet'), str(state), str(secret)])
            new = fingerprint([RUN, packet, str(root), str(state), str(secret)])
            key = 'operator-launch:' + RUN
            recovery.progress(key, prior)
            with (patch.object(resume, 'OLD_LAUNCH', prior),
                  patch.object(resume, 'STOPPED_PROFILE', fingerprint(profile)),
                  patch('tools.orbita_operator.checked_packet', return_value=old),
                  patch.object(launcher.subprocess,'check_output',side_effect=checked_output),
                  patch.object(launcher,'reconcile_worker') as reconcile,
                  patch.object(launcher,'PilotWindow') as window):
                def launch():
                    launcher.launch_locked(args, packet, root, state)
                window.return_value.remaining.side_effect = PilotStop('pilot_deadline_exceeded')
                with self.assertRaisesRegex(PilotStop,'pilot_deadline_exceeded'):
                    launch()
                self.assertEqual(recovery.progress(key), prior)
                window.return_value.remaining.side_effect = None
                other = home/'other-key'
                other.touch()
                args.github_token_file = other
                with self.assertRaisesRegex(PilotStop,'operator_launch_changed'):
                    launch()
                reconcile.assert_not_called()
                args.github_token_file = secret
                reconcile.side_effect = PilotStop('prior_worker_active')
                with self.assertRaisesRegex(PilotStop,'prior_worker_active'):
                    launch()
                self.assertEqual(recovery.progress(key), prior)
                reconcile.reset_mock(side_effect=True)
                for _ in range(2):
                    with self.assertRaises(ReachedWorkerCreate):
                        launch()
                    self.assertEqual(recovery.progress(key), new)
                self.assertEqual([call.args[2] for call in reconcile.call_args_list], [prior,new,new])
