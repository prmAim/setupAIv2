"""Offline review authorization boundary, with no worker credentials."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.cycle_recovery import fingerprint


class ScopedReviewTests(unittest.TestCase):
    def test_grant_is_bound_to_one_window_and_one_input(self):
        from tools.orbita_review_worker import read_grant, INPUT_DIGEST
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'approval.json'
            grant = dict(authorized=True, packet=INPUT_DIGEST, action='review-published',
                         start=1000, expires=4600, worker_commit='b'*40)
            def read(value, now=1000):
                path.write_text(json.dumps(value))
                return read_grant(path, now=now, revision='b'*40)
            self.assertEqual(read(grant), fingerprint(grant))
            with self.assertRaises(PermissionError):
                read(grant | dict(packet='ebe6eaff064bda41c268388150ca50779cd1229772809804157ce9de52401a2c'))
            for updates in [dict(authorized=1),dict(authorized=False),dict(packet='different'),
                            dict(action='implement'),dict(expires=4601),dict(start=True),dict(worker_commit='a'*40)]:
                with self.assertRaises(PermissionError):
                    read(grant | updates)
            for now in [999,4600]:
                with self.assertRaises(PermissionError):
                    read(grant, now)

    def test_context_substitution_stops_before_model(self):
        from tools.orbita_review_worker import valid_invocation
        ctx = dict(phase='review-published', repository='prmAim/orbita', issue_number=64,
                   pr=65, head='245bb54b27dd14002ea1e9c1015f10bab236cfd9', criteria=['fixture'])
        from unittest.mock import patch
        with patch('tools.orbita_review_worker.CONTEXT_DIGEST', fingerprint(ctx)):
            self.assertTrue(valid_invocation('review-published','code-review',ctx,[]))
            for role, skill, other, tools in [('implement','code-review',ctx,[]),
                    ('review-published','implement',ctx,[]),('review-published','code-review',ctx,['writer']),
                    ('review-published','code-review',ctx | dict(pr=66),[]),
                    ('review-published','code-review',ctx | dict(head='a'*40),[])]:
                self.assertFalse(valid_invocation(role,skill,other,tools))

    def test_review_user_matches_private_packet_and_ledger(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from tools.orbita_review_worker import review_user

        root, state = Mock(), Mock()
        root.stat.return_value = SimpleNamespace(st_uid=1201)
        state.stat.return_value = SimpleNamespace(st_uid=1201, st_mode=0o40700)
        with patch('os.geteuid', return_value=1201, create=True), patch('os.getegid', return_value=1202, create=True):
            self.assertEqual(review_user(root, state), '1201:1202')
            state.stat.return_value.st_mode = 0o40755
            with self.assertRaisesRegex(ValueError, 'review_ledger_not_private'):
                review_user(root, state)
            state.stat.return_value.st_mode = 0o40700
            state.stat.return_value.st_uid = 0
            with self.assertRaisesRegex(ValueError, 'review_owner_unconfirmed'):
                review_user(root, state)
        root.stat.return_value.st_uid = state.stat.return_value.st_uid = 0
        with patch('os.geteuid', return_value=0, create=True), patch('os.getegid', return_value=0, create=True):
            with self.assertRaisesRegex(ValueError, 'review_owner_unconfirmed'):
                review_user(root, state)

    def test_owner_failure_precedes_private_reads(self):
        from unittest.mock import Mock, patch
        from tools.orbita_review_worker import container_args

        packet = Mock()
        packet.stat.side_effect = PermissionError()
        with patch('os.geteuid', return_value=1201, create=True), patch('os.getegid', return_value=1202, create=True):
            for readback in (False, True):
                with self.assertRaisesRegex(ValueError, 'review_owner_unconfirmed'):
                    with container_args(packet, None if readback else Mock(), Mock(), 'b'*40,
                                        claim_state=Mock(), readback=readback):
                        self.fail('unexpected launch')
        packet.iterdir.assert_not_called()

    def test_host_builds_only_isolated_worker_and_requires_existing_claim(self):
        from unittest.mock import patch
        import subprocess
        from tools.orbita_review_worker import container_args
        from tools.orbita_operator_recovery import RUN, CLAIM_ID
        from tools.orbita_pilot_worker import PilotStop
        revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
        with TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp).resolve()):
            root, grant = Path.home()/'input', Path.home()/'grant'
            run_dir = Path.home()/'setupai-orbita64'/RUN
            prior, state = run_dir/'state', run_dir/'review-ledger-65-245bb54'
            for path in (root,grant,state,prior):
                path.mkdir(parents=True)
            (grant/'approval.json').write_text('{"authorized":false}')
            claims = prior/'claims'
            claims.mkdir()
            spec = dict(run=RUN,runtime_image='pinned-image')
            with patch('tools.orbita_review_worker.load_input', return_value=(spec, {})), patch(
                    'tools.orbita_review_worker.review_user', return_value='1201:1202'):
                def command():
                    return container_args(root,grant,state,revision,claim_state=prior)
                with self.assertRaisesRegex(PilotStop,'claim_journal_changed'), command():
                    self.fail('missing claim admitted')
                (claims/f'64.{RUN}.35400207.{CLAIM_ID}').touch()
                with command() as argv:
                    self.assertIn('--user=1201:1202',argv)
                    self.assertIn('--network=none',argv)
                    self.assertIn(f'type=bind,source={root},target=/review-input,readonly',argv)
                    self.assertIn(f'type=bind,source={grant},target=/review-grant,readonly',argv)
                    self.assertIn(f'type=bind,source={state},target=/state',argv)
                    self.assertEqual(argv[-4:],['pinned-image','-B','-m','tools.orbita_review_worker'])
                    self.assertFalse(any('type=volume' in a or 'docker.sock' in a for a in argv))

                with container_args(root,None,state,revision,claim_state=prior,readback=True) as argv:
                    self.assertIn('--user=1201:1202',argv)
                    self.assertEqual(argv[-1],'--readback')
                    self.assertIn(f'type=bind,source={state},target=/state,readonly',argv)
                    self.assertFalse(any('/review-grant' in a for a in argv))
                alternate = run_dir/'review-ledger-65-9d9a2a5'
                alternate.mkdir()
                for unsafe_state in (alternate, prior, claims, Path(temp).resolve()):
                    with self.assertRaisesRegex(ValueError,'invalid review mounts'):
                        with container_args(root,grant,unsafe_state,revision,claim_state=prior):
                            self.fail('historical state exposed')
                (state/'history.sqlite').touch()
                with self.assertRaisesRegex(ValueError,'invalid review mounts'), command():
                    self.fail('unrelated ledger exposed')
