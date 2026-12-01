"""Failures remain diagnosable without exposing adapter or filesystem messages."""
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.draft import AdapterFailure, Draft, Profile


class DraftDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.profile = Profile('fixture/orbita', 'main', 'a' * 40, 'solution.py',
                               sha256(b'old').hexdigest(), 'sha256:' + 'b' * 64,
                               b'', b'', 'c' * 40, (('-m', 'unittest', 'tests.test_solution'),),
                               (('tests/test_solution.py', 'd' * 64),))
        self.claim = dict(repo=self.profile.repo, number=1, owner='fixture',
                          claim_id='claim', run_id='e' * 32)
        self.remote = Mock()
        self.evidence = dict(commands=[list(c) for c in self.profile.commands],
                             edit_sha256=sha256(b'new').hexdigest(), tree='f' * 40,
                             baseline=self.profile.project_tree, protected=dict(self.profile.protected),
                             inspected_image=self.profile.image, image=self.profile.image,
                             status='passed', container='1' * 64, exit=0, duration_ms=1)
        self.draft = Draft(self.profile, self.directory, Mock(return_value={'solution.py': b'new'}),
                           Mock(return_value=self.evidence), self.remote, self.directory / 'journal.db')
        snapshot = patch.object(Profile, 'snapshot', return_value=b'old')
        self.snapshot = snapshot.start()
        self.addCleanup(snapshot.stop)

    def invoke(self):
        report = self.draft(self.claim, {}, Mock())
        self.assertNotIn('PRIVATE_MESSAGE', json.dumps(report))
        return report

    def test_sqlite_open_failure_is_not_reported_as_not_run(self):
        self.draft.journal = self.directory / 'missing' / 'journal.db'
        report = self.invoke()
        self.assertEqual((report['status'], report['failure_stage']), ('journal_error', 'candidate'))
        self.draft.propose.assert_not_called()
        self.remote.prepare.assert_not_called()

    def test_gate_validation_failure_has_sanitized_stage(self):
        self.draft.gate.side_effect = ValueError('PRIVATE_MESSAGE')
        report = self.invoke()
        self.assertEqual((report['status'], report['failure_stage']), ('validation_failed', 'evidence'))
        self.remote.prepare.assert_not_called()

    def test_prepared_candidate_must_match_engineering_tree_before_remote_writes(self):
        self.draft.prepared = dict(data=b'new', evidence=self.evidence, tree='9' * 40, body='Reviewed PR')
        self.assertEqual(self.invoke()['status'], 'invalid_evidence')
        self.draft.propose.assert_not_called()
        self.draft.gate.assert_not_called()
        self.remote.prepare.assert_not_called()

    def test_snapshot_io_and_unknown_adapter_failures_are_classified(self):
        for error, status in ((OSError('PRIVATE_MESSAGE'), 'io_error'),
                              (AdapterFailure('PRIVATE_MESSAGE'), 'adapter_error')):
            with self.subTest(status=status):
                self.snapshot.side_effect = error
                report = self.invoke()
                self.assertEqual((report['status'], report['failure_stage']), (status, 'snapshot'))

    def test_failed_write_preserves_uncertainty_and_is_never_retried(self):
        head = '2' * 40
        self.remote.ref.side_effect = lambda repo, branch: self.profile.revision if branch == 'main' else None
        self.remote.drafts.return_value = []
        self.remote.prepare.return_value = head
        self.remote.commit.return_value = dict(sha=head, tree=dict(sha=self.evidence['tree']),
                                               parents=[dict(sha=self.profile.revision)])
        for error in (ValueError('PRIVATE_MESSAGE'), OSError('PRIVATE_MESSAGE'),
                      sqlite3.OperationalError('PRIVATE_MESSAGE'), AdapterFailure('auth_expired')):
            with self.subTest(error=type(error).__name__):
                self.draft.journal = self.directory / (type(error).__name__ + '.db')
                self.remote.create_ref.reset_mock()
                self.remote.create_ref.side_effect = error
                report = self.invoke()
                self.assertEqual((report['status'], report['failure_stage']),
                                 ('write_unconfirmed', 'publication'))
                self.assertEqual(self.invoke()['status'], 'write_unconfirmed')
                self.remote.create_ref.assert_called_once()
                self.remote.create_draft.assert_not_called()


if __name__ == '__main__':
    unittest.main()
