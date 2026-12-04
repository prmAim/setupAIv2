import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tools.claim_issue import ForeignComment
from tools.orbita_operator_github import OperatorGitHub
from tools.orbita_operator import require_current
from tools.orbita_operator_launch import reconcile_worker
from tools.orbita_pilot_worker import PilotStop
from tools.select_issue import Diagnostic


class OperatorCommandTests(unittest.TestCase):
    def test_missing_grant_stops_before_inputs_credentials_or_effects(self):
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run([sys.executable, '-m', 'tools.orbita_operator', 'worker',
                '--run', '1'*32, '--root', root], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, '')
            self.assertEqual(json.loads(result.stderr)['stop_reason'], 'orbita_permission_missing')
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_historical_offline_snapshot_does_not_grant_launch(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            (folder / 'snapshot.json').write_text('{"live_authorized": false}')
            result = subprocess.run([sys.executable, '-m', 'tools.orbita_operator', 'launch',
                '--run', '1'*32, '--root', root], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)['stop_reason'], 'orbita_permission_missing')
            self.assertEqual(list(folder.iterdir()), [folder / 'snapshot.json'])

    def test_second_page_foreign_comment_stops_before_claim(self):
        request = Mock(side_effect=[[dict(id=i,user=dict(id=123)) for i in range(1,101)],
                                    [dict(id=101,user=dict(id=456))]])
        source = OperatorGitHub(request,123)
        with self.assertRaises(ForeignComment) as raised:
            source.claim('prmAim/orbita',64,'fixture')
        self.assertEqual(raised.exception.comment_id,101)
        self.assertEqual([c.args[1].split('&')[-1] for c in request.call_args_list],['page=1','page=2'])
        self.assertTrue(all(c.args[0]=='GET' for c in request.call_args_list))

    def test_scope_does_not_accept_another_repo_or_issue(self):
        request = Mock()
        source = OperatorGitHub(request,123)
        with self.assertRaises(Diagnostic):
            source.claim('prmAim/orbita',65,'fixture')
        with self.assertRaises(Diagnostic):
            source.read(['--method','GET','repos/prmAim/other'])
        request.assert_not_called()

    def test_replacement_grant_raises_before_request(self):
        with patch('tools.orbita_operator.granted_packet',return_value={'new':'packet'}):
            with self.assertRaisesRegex(PilotStop,'orbita_scope_changed'):
                require_current(Path('unused'),'a'*32,{'original':'packet'})

    def test_restart_removes_only_its_own_stopped_worker(self):
        cid = 'e'*64
        name = 'fixture'
        for status, binding, expected in [('running','own','prior_worker_active'),
                ('exited','another','worker_identity_unconfirmed'),('exited','own',None),('created','own',None)]:
            row = dict(Id=cid,Name='/fixture',Image='image',Config=dict(Labels={'setupai.orbita.pilot':binding}),
                       State=dict(Status=status,Running=status=='running'))
            with self.subTest(status=status,binding=binding), patch('subprocess.check_output',
                    side_effect=[cid,json.dumps([row])]), patch('subprocess.run') as remove:
                if expected:
                    with self.assertRaisesRegex(PilotStop,expected):
                        reconcile_worker(['docker'],name,'own','image')
                    remove.assert_not_called()
                else:
                    reconcile_worker(['docker'],name,'own','image')
                    self.assertEqual(remove.call_args.args[0],['docker','rm',cid])

    def test_worker_model_options_require_current_readonly_packet(self):
        from tools.orbita_operator_launch import model_worker_args
        from tools.cycle_recovery import fingerprint
        from tools import orbita_operator as operator

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in ('approval.json', 'snapshot.json', 'base.json', 'issue.md'):
                (root / name).touch()
            revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
            packet = dict(live_authorized=True, candidate_runtime_image='fixture-image', setupai_commit=revision)
            run = 'a' * 32
            def prepare():
                return model_worker_args(root, run, packet, ['-m', 'fixture_review'])
            with patch.object(operator, 'granted_packet', return_value=packet) as check:
                with prepare() as (source, options):
                    check.assert_called_once_with(root, run)
                    self.assertTrue((source / 'tools/orbita_operator_model.py').is_file())
                    self.assertIn(f'type=bind,source={root},target=/operator,readonly', options)
                    self.assertIn('--env=SETUPAIV2_OPERATOR_RUN=' + run, options)
                    self.assertIn('--env=SETUPAIV2_OPERATOR_PACKET=' + fingerprint(packet), options)
                    self.assertEqual(options[-4:], ['fixture-image', '-B', '-m', 'fixture_review'])
                packet['setupai_commit'] = '0' * 40
                with self.assertRaisesRegex(PilotStop, 'operator_revision_changed'), prepare():
                    self.fail('unexpected worker arguments')
            with patch.object(operator, 'granted_packet', return_value={}):
                with self.assertRaisesRegex(PilotStop, 'orbita_scope_changed'), prepare():
                    self.fail('unexpected worker arguments')
