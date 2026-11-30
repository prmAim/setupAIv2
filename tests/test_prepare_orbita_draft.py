"""Full verification evidence must survive independent publisher admission."""
import copy
import json
from pathlib import Path
import unittest

from tools.orbita_runner import COMMANDS
from tools.prepare_orbita_draft import verify_stage


class DraftEvidenceTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / 'docs/validation/orbita-offline-cycle-20261130.json'
        self.stage = json.loads(path.read_text(encoding='utf-8'))['orbita_build']['stages'][-1]
        self.stage['missing_classes'] = []

    def test_loader_checks_architecture_evidence_even_with_success_exit(self):
        verify_stage(self.stage, *COMMANDS[-2])
        for reports in ([], self.stage['test_reports'][:-1]):
            with self.subTest(reports=len(reports)), self.assertRaises(ValueError):
                verify_stage(dict(self.stage, test_reports=reports), *COMMANDS[-2])

    def test_full_verify_requires_both_report_families(self):
        stage = copy.deepcopy(self.stage)
        stage['command'] = list(COMMANDS[-1][1])
        for record in stage['test_reports']:
            record['kind'] = 'failsafe-reports'
        with self.assertRaisesRegex(ValueError, 'missing Maven reports'):
            verify_stage(stage, *COMMANDS[-1])
