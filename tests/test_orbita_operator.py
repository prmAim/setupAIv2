import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from tools.claim_issue import ForeignComment
from tools.orbita_operator_github import OperatorGitHub
from tools.select_issue import Diagnostic


class OperatorCommandTests(unittest.TestCase):
    def test_missing_grant_stops_before_inputs_credentials_or_effects(self):
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run([sys.executable, '-m', 'tools.orbita_operator', 'worker',
                '--run', '1'*32, '--root', root], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)['stop_reason'], 'orbita_permission_missing')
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
