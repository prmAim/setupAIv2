"""The queue operator uses only a sealed offline scope and the reviewed Git tree."""
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from tools import orbita_operator_queue as queue
from tools import orbita_operator
from tools.orbita_runner import reviewed_it_run, verify_stage


class OfflineQueueOperatorTests(unittest.TestCase):
    def test_only_exact_commands_and_reviewed_tree_can_reach_it_engine(self):
        for number in (20, 21):
            profile = queue.profile_for(number)
            for item in profile['checks']:
                commands = ((item['cwd'], tuple(item['argv'])),)
                self.assertTrue(reviewed_it_run(queue.TREE, commands))
                self.assertFalse(reviewed_it_run('a' * 40, commands))
                self.assertFalse(reviewed_it_run(queue.TREE, (('backend', ('sh',)),)))

    def test_replacement_is_atomic_and_issue_scoped(self):
        profile = queue.profile_for(21)
        path = profile['writable_files'][0]
        base = {path: b'original'}
        for invalid in ('../x', '/tmp/outside', 'backend/pom.xml', queue.profile_for(20)['writable_files'][0]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                queue.candidate_files(profile, base, {path: 'first', invalid: 'forbidden'})
            self.assertEqual(base[path], b'original')
        self.assertEqual(queue.candidate_files(profile, base, {path: 'replacement'})[path], b'replacement')
        self.assertEqual(base[path], b'original')

    def test_operator_denies_changed_tree_before_engine_or_grant(self):
        profile = queue.profile_for(20)
        files = {p: b'original' for p in profile['writable_files']}
        modes = {p: '100644' for p in files}
        with patch('tools.orbita_runner.export_tree', return_value=(files, modes, queue.TREE)), \
                patch('tools.verify_orbita_postgres.run_reviewed') as runner, \
                patch('tools.orbita_operator.granted_packet') as grant, redirect_stdout(StringIO()) as output:
            code = orbita_operator.main(['queue-offline', 'check', '--issue', '20', '--repository', 'fixture'])
        self.assertEqual(code, 1)
        self.assertIn('candidate_requires_it_review', output.getvalue())
        runner.assert_not_called()
        grant.assert_not_called()

    def test_targeted_verify_requires_selected_classes_in_failsafe_reports(self):
        command = ('sh', 'mvnw', '-Dit.test=RequiredIT', 'verify')
        row = dict(kind='surefire-reports', name='TEST-ru.RequiredIT.xml', tests=1, failures=0, errors=0, skipped=0)
        it = row | dict(kind='failsafe-reports', name='TEST-ru.OtherIT.xml')
        stage = dict(directory='backend', command=list(command), exit=0, missing_classes=[], test_reports=[row, it])
        with self.assertRaisesRegex(ValueError, 'missing required integration tests'):
            verify_stage(stage, 'backend', command)
        it['name'] = 'TEST-ru.RequiredIT.xml'
        verify_stage(stage, 'backend', command)
