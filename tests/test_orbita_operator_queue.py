"""The queue operator uses only a sealed offline scope and the reviewed Git tree."""
import unittest
from contextlib import redirect_stdout
import json
from io import StringIO
import subprocess
import copy
from pathlib import Path
import tempfile
from unittest.mock import patch

from tools import orbita_operator_queue as queue
from tools import orbita_operator
from tools.orbita_runner import reviewed_it_run, verify_stage
from tools.cycle_recovery import Recovery, fingerprint


class QueueClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.recovery = Recovery(Path(self.tmp.name) / 'controller.sqlite')
        self.first, self.second = '1' * 32, '2' * 32
        self.sha, self.tree = 'e' * 40, 'f' * 40
        self.claim = dict(repo='prmAim/orbita', number=21, run_id=self.second, owner=123, claim_id=42)
        self.task = dict(repository='prmAim/orbita', issue_number=21, run_id=self.second, ready=True)
        self.previous = dict(binding=dict(expected=dict(repository='prmAim/orbita', issue_number=20, base='main')),
            merge='merged', merge_commit=self.sha, next_action='dispatched', task=self.task,
            main_ci=dict(status='success', runs=[dict(head_sha=self.sha, event='push', head_branch='main',
                status='completed', conclusion='success')]),
            closeout=dict(complete=True, receipts=dict(criteria={}, comment={}, close={}),
                readback=dict(repository='prmAim/orbita', issue_number=20, main_sha=self.sha,
                    state='closed', state_reason='completed')))
        self.recovery.progress(self.first, self.previous)
        self.recovery.next_task(self.first, 'prmAim/orbita', [self.task], merged=True)

    def bind(self, **changes):
        return queue.claim_profile(self.recovery, self.claim, **(dict(repository='prmAim/orbita',
            revision=self.sha, tree=self.tree, predecessor=self.first) | changes))

    def test_restart_keeps_exact_claim_profile_and_confirmed_merge_base(self):
        first = self.bind()
        self.recovery = Recovery(self.recovery.path)
        self.assertEqual(self.bind(), first)
        self.assertEqual(first['revision'], self.previous['merge_commit'])
        self.assertEqual(first['profile'], queue.profile_for(21))
        self.assertFalse(first['live_authorized'])
        self.claim['claim_id'] += 1
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_claim_profile_changed'):
            self.bind()

    def test_second_claim_accepts_reviewed_unchanged_main(self):
        previous = self.previous
        previous.pop('merge_commit')
        previous.pop('merge')
        previous.update(outcome='no_changes', verified_main=self.sha)
        previous['binding'].update(outcome='no_changes', ci=dict(workflows={'1': 'ci.yml'}))
        previous['binding']['expected'].update(head=self.sha, tree=self.tree)
        previous['main_ci']['runs'][0].update(workflow_id=1, path='ci.yml')
        previous['closeout']['prepared'] = dict(checked=['20.1'])
        receipt = dict(binding=dict(repository='prmAim/orbita', issue=20, head=self.sha,
            tree=self.tree, main_sha=self.sha), evidence={'20.1': dict(met=True, sha=self.sha)})
        previous['result_verification'] = dict(receipt=receipt, review=dict(binding=fingerprint(receipt),
            approved=True, independent=True, reviewer='fixture', findings=[]))
        self.recovery.progress(self.first, previous)
        bound = self.bind()
        self.assertEqual(bound['revision'], self.sha)
        self.assertEqual(bound['profile']['issue'], 21)

    def test_unconfirmed_predecessor_cannot_supply_second_base(self):
        mutations = [lambda p: p['main_ci'].update(status='failure'),
            lambda p: p['main_ci']['runs'][0].update(head_sha='a' * 40),
            lambda p: p['main_ci']['runs'][0].update(event='pull_request'),
            lambda p: p['closeout'].update(complete=False),
            lambda p: p['closeout']['readback'].update(state='open'),
            lambda p: p['closeout']['readback'].update(state_reason='not_planned'),
            lambda p: p.update(next_action='dispatch'),
            lambda p: p['task'].update(run_id='3' * 32),
            lambda p: p['binding']['expected'].update(repository='other/repo'),
            lambda p: p['binding']['expected'].update(issue_number=19)]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                previous = copy.deepcopy(self.previous)
                mutate(previous)
                self.recovery.progress(self.first, previous)
                with self.assertRaisesRegex(queue.ScopeStop, 'queue_predecessor_unconfirmed'):
                    self.bind()
                self.assertIsNone(self.recovery.progress('queue-profile:' + self.second))
        self.recovery.progress(self.first, self.previous)
        for changes in (dict(revision=queue.REVISION), dict(predecessor='3' * 32), dict(predecessor=None)):
            with self.subTest(changes=changes), self.assertRaises(queue.ScopeStop):
                self.bind(**changes)

    def test_initial_claim_requires_pinned_base_and_own_scope(self):
        self.claim.update(number=20, run_id=self.first)
        receipt = self.bind(revision=queue.REVISION, tree=queue.TREE, predecessor=None)
        self.assertEqual(receipt['profile'], queue.profile_for(20))
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_initial_base_changed'):
            self.bind(predecessor=None)

    def checkpoint(self):
        bound = self.bind()
        self.recovery.progress('profile:' + self.second, dict(claim=self.claim, claim_profile=bound,
            binding=dict(profile=dict(repo='prmAim/orbita'), revision=self.sha)))
        return bound

    def test_operator_exports_second_claim_merge_and_keeps_new_tree_out_of_it(self):
        bound = self.checkpoint()
        files = {p: b'merged content' for p in queue.profile_for(21)['writable_files']}
        modes = dict.fromkeys(files, '100644')
        for action, expected_code in [('stage', 0), ('check', 1)]:
            with patch('tools.orbita_runner.export_tree', return_value=(files, modes, self.tree)) as export, \
                    patch('tools.project_gate.tree_id', return_value=self.tree), \
                    patch('tools.verify_orbita_postgres.run_reviewed') as runner, redirect_stdout(StringIO()) as out:
                code = orbita_operator.main(['queue-offline', action, '--issue', '21', '--repository', 'fixture',
                    '--controller-state', str(self.recovery.path), '--run', self.second, '--predecessor', self.first])
            self.assertEqual(code, expected_code)
            export.assert_called_once_with(Path('fixture'), self.sha, expected_tree=self.tree)
            runner.assert_not_called()
            result = json.loads(out.getvalue())
            if action == 'stage':
                self.assertEqual(result['claim_profile'], bound)
                self.assertEqual(result['revision'], self.sha)
            else:
                self.assertEqual(result['reason'], 'candidate_requires_it_review')

    def test_checkpoint_cannot_select_another_issue_profile(self):
        self.checkpoint()
        with patch('tools.orbita_runner.export_tree') as export, redirect_stdout(StringIO()) as out:
            code = orbita_operator.main(['queue-offline', 'stage', '--issue', '20', '--repository', 'fixture',
                '--controller-state', str(self.recovery.path), '--run', self.second, '--predecessor', self.first])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())['reason'], 'queue_checkpoint_claim_mismatch')
        export.assert_not_called()

    def test_operator_reads_real_local_merge_commit_from_second_checkpoint(self):
        repo = Path(self.tmp.name) / 'orbita'
        repo.mkdir()
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Offline fixture',
                '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false', *args],
                check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-b', 'main')
        for path in queue.profile_for(21)['writable_files']:
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('before issue 20\n')
        git('add', '.')
        git('commit', '-m', 'Fixture baseline')
        git('switch', '-c', 'issue-20')
        (repo / queue.profile_for(21)['writable_files'][0]).write_text('confirmed issue 20 change\n')
        git('add', '.')
        git('commit', '-m', 'Fixture issue 20')
        git('switch', 'main')
        git('merge', '--no-ff', '-m', 'Fixture merge 20', 'issue-20')
        self.sha, self.tree = git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}')
        self.previous['merge_commit'] = self.sha
        self.previous['main_ci']['runs'][0]['head_sha'] = self.sha
        self.previous['closeout']['readback']['main_sha'] = self.sha
        self.recovery.progress(self.first, self.previous)
        self.checkpoint()
        with patch('tools.verify_orbita_postgres.run_reviewed') as runner, redirect_stdout(StringIO()) as out:
            code = orbita_operator.main(['queue-offline', 'stage', '--issue', '21', '--repository', str(repo),
                '--controller-state', str(self.recovery.path), '--run', self.second, '--predecessor', self.first])
        result = json.loads(out.getvalue())
        self.assertEqual((code, result['revision'], result['tree']), (0, self.sha, self.tree))
        self.assertEqual(result['claim_profile']['profile'], queue.profile_for(21))
        runner.assert_not_called()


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
