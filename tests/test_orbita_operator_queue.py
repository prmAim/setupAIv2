"""The queue operator uses only a sealed offline scope and the reviewed Git tree."""
import unittest
from contextlib import redirect_stdout
import json
from io import StringIO
import subprocess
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

    def test_missing_revision_is_an_offline_stop_before_engine(self):
        with patch('tools.orbita_runner.subprocess.run', side_effect=subprocess.CalledProcessError(128, 'git')) as git, \
                patch('tools.verify_orbita_postgres.run_reviewed') as runner, redirect_stdout(StringIO()) as output:
            code = orbita_operator.main(['queue-offline', 'stage', '--issue', '20', '--repository', 'partial'])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue())['reason'], 'offline_git_objects_unavailable')
        env = git.call_args.kwargs['env']
        self.assertEqual((env['GIT_ALLOW_PROTOCOL'], env['GIT_NO_LAZY_FETCH']), ('', '1'))
        runner.assert_not_called()

    def test_missing_full_it_receipt_preserves_targeted_pass(self):
        profile = queue.profile_for(21)
        files = {p: b'fixture' for p in profile['writable_files']}
        modes = dict.fromkeys(files, '100644')
        expected = [(c['cwd'], tuple(c['argv'])) for c in profile['checks']]
        row = dict(kind='surefire-reports', name='TEST-ru.Unit.xml', tests=1, failures=0, errors=0, skipped=0)
        reports = [row] + [row | dict(kind='failsafe-reports', name=f'TEST-ru.orbita.copy.{name}.xml')
                           for name in ('CopyLifecycleIT', 'CommitRecoveryIT', 'CapitalTimingIT')]
        def run(candidate, permissions, commands, *, deadline):
            directory, command = commands[0]
            stage = dict(directory=directory, command=list(command), exit=0,
                         missing_classes=[], test_reports=reports if command == expected[0][1] else reports[:-1])
            return dict(status='passed', stages=[stage])
        with patch('tools.orbita_runner.export_tree', return_value=(files, modes, queue.TREE)), \
                patch('tools.project_gate.tree_id', return_value=queue.TREE), \
                patch('tools.orbita_pilot_worker.RunnerDeadline.after', return_value=None), \
                patch('tools.verify_orbita_postgres.run_reviewed', side_effect=run) as runner, \
                redirect_stdout(StringIO()) as output:
            code = orbita_operator.main(['queue-offline', 'check', '--issue', '21', '--repository', 'fixture'])
        result = json.loads(output.getvalue())
        self.assertEqual([call.args[2] for call in runner.call_args_list], [(cmd,) for cmd in expected])
        self.assertEqual((code, result['status'], result['reports'][0]['status']), (1, 'stopped', 'passed'))
        self.assertEqual(result['reports'][1]['missing_it_classes'], ['ru.orbita.copy.CapitalTimingIT'])
