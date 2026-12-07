"""Disabled packet and exact-tree IT policy, with no external effects."""
import copy
from contextlib import redirect_stdout, contextmanager
from io import StringIO
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tools.cycle_recovery import Recovery, fingerprint
from tools import orbita_operator as operator
from tools import orbita_operator_packet as packet
from tools import orbita_operator_queue as queue
from tools import orbita_operator_it_policy as policy
from tools import verify_orbita_postgres as postgres
from tools.project_gate import tree_id


def fixture_packet():
    return packet.packet_for('a' * 40, 'sha256:' + 'a' * 64, '1' * 32,
                             dict.fromkeys(postgres.IMAGES, 'sha256:' + 'b' * 64))


class PacketTests(unittest.TestCase):
    def test_duplicate_json_keys_stop_each_packet_command_before_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            invalid = root / 'duplicate.json'
            invalid.write_text('{"binding": "first", "binding": "second"}')
            images = root / 'images.json'
            images.write_text(json.dumps(fixture_packet()['engine_images']))
            output = root / 'prepared.json'
            prepare = ['prepare', '--output', str(output), '--run', '1' * 32,
                '--runtime-image', 'sha256:' + 'a' * 64,
                '--issue20', str(invalid), '--issue21', str(invalid)]
            commands = [prepare + ['--engine-image-ids', str(path)] for path in (invalid, images)]
            commands += [[action, '--packet', str(invalid)] for action in ('inspect', 'launch')]
            commands += [['rehearse', '--packet', str(invalid), '--root', str(root / 'rehearsal')]]
            for args in commands:
                with self.subTest(args=args), \
                        patch.object(packet, 'local_revision', return_value='a' * 40), \
                        patch.object(operator, 'granted_packet') as grant, \
                        patch.object(postgres, 'docker_command') as docker, redirect_stdout(StringIO()) as out:
                    code = operator.main(['queue-packet', *args])
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out.getvalue()), dict(status='stopped',
                    reason='queue_packet_input_unconfirmed', authorized=False))
                grant.assert_not_called()
                docker.assert_not_called()
                self.assertFalse(output.exists())
                self.assertFalse((root / 'rehearsal').exists())

    def test_packet_is_disabled_and_seals_pair_order_limits_and_scope(self):
        value = fixture_packet()
        self.assertEqual(packet.validate(value), value)
        self.assertFalse(value['authorized'])
        self.assertEqual(value['live_budget'], 0)
        self.assertEqual(value['tasks'][1]['run'], fingerprint(['1' * 32, packet.REPOSITORY, 21])[:32])
        mutations = [lambda p: p.update(authorized=True), lambda p: p.update(live_budget=1),
            lambda p: p.update(it_authorized=True), lambda p: p.update(night_enabled=True),
            lambda p: p['limits'].update(partial_handoff=True),
            lambda p: p['limits'].update(total_seconds=7201),
            lambda p: p['it_policy'].update(preserve_tests=False),
            lambda p: p['tasks'][1].update(base='initial'),
            lambda p: p['tasks'][1].update(run='3' * 32),
            lambda p: p['tasks'][0]['profile']['checks'][0]['argv'].append('exec'),
            lambda p: p.update(skills_bundle='f' * 64), lambda p: p.update(unknown=True)]
        for mutate in mutations:
            changed = copy.deepcopy(value)
            mutate(changed)
            with self.subTest(mutation=mutate), self.assertRaises(queue.ScopeStop):
                packet.validate(changed)
        self.assertEqual(fixture_packet(), value)

    def test_launch_stops_before_any_live_adapter_or_runner(self):
        value = fixture_packet()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'packet.json'
            path.write_text(json.dumps(dict(packet=value, digest=fingerprint(value))))
            with patch.object(packet, 'local_revision', return_value=value['operator_commit']), \
                    patch.object(operator, 'granted_packet') as grant, \
                    patch.object(postgres, 'docker_command') as docker, redirect_stdout(StringIO()) as out:
                code = operator.main(['queue-packet', 'launch', '--packet', str(path)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())['reason'], 'queue_live_disabled')
            grant.assert_not_called()
            docker.assert_not_called()
            value['authorized'] = True
            path.write_text(json.dumps(dict(packet=value, digest=fingerprint(value))))
            with self.assertRaisesRegex(queue.ScopeStop, 'queue_packet_changed'):
                packet.read_packet(path)

    def test_issue_snapshot_drift_refuses_preparation(self):
        value = fixture_packet()
        rows = [dict(number=t['issue'], node_id=t['node_id'], repository_url='https://api.github.com/repos/'
            + packet.REPOSITORY, body='changed', state='open', assignees=[]) for t in value['tasks']]
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_issue_snapshot_changed'):
            packet.verify_sources(value, rows)
        rows[0]['body'] = None
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_issue_snapshot_changed'):
            packet.verify_sources(value, rows)

    def test_deadline_remains_a_stable_operator_stop(self):
        from tools.orbita_pilot_worker import PilotStop
        with patch.object(queue, 'execute', side_effect=PilotStop('pilot_deadline_exceeded')), \
                redirect_stdout(StringIO()) as out:
            code = operator.main(['queue-offline', 'check', '--issue', '20', '--repository', 'fixture'])
        self.assertEqual((code, json.loads(out.getvalue())['reason']), (1, 'pilot_deadline_exceeded'))


class ITPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.recovery = Recovery(Path(self.tmp.name) / 'state.sqlite')
        self.base = {p: b'class Fixture {}\n' for scope in queue.profiles() for p in scope['writable_files']}
        self.modes = dict.fromkeys(self.base, '100644')
        tree_pin = patch.object(packet, 'TREE', tree_id(self.base, self.modes))
        tree_pin.start()
        self.addCleanup(tree_pin.stop)
        self.packet = fixture_packet()
        self.claim = dict(repo=packet.REPOSITORY, number=20, run_id='1' * 32, owner=packet.OWNER, claim_id=42)
        self.bound = queue.claim_profile(self.recovery, self.claim, repository=packet.REPOSITORY,
            revision=queue.REVISION, tree=tree_id(self.base, self.modes))
        self.files = self.base | {queue.profile_for(20)['writable_files'][0]: b'class Changed {}\n'}
        self.context = policy.candidate_binding(self.packet, self.bound, self.base, self.files, self.modes)
        self.digest = fingerprint(self.context)
        now = time.time()
        clock_pin = patch.object(policy, 'clock_now', return_value=('fixture-clock', now))
        clock_pin.start()
        self.addCleanup(clock_pin.stop)
        self.grant = dict(binding=self.digest, authorized=True, owner=packet.OWNER, clock_id='fixture-clock',
                          issued_at=now-1, expires_at=now+100)
        self.review = dict(binding=self.digest, approved=True, independent=True, reviewer_run='3' * 32,
            role='it-safety', skills_bundle=self.packet['skills_bundle'], findings=[], tests_preserved=True)

    def admission(self):
        return policy.admit(self.context, lambda: self.grant, lambda: self.review)

    def test_role_reads_dependency_but_mixed_write_leaves_saved_candidate_unchanged(self):
        from tools.orbita_operator_candidate import QueueCandidate
        candidate = QueueCandidate(self.packet, self.bound, self.base, self.modes,
            self.recovery, {'criteria': ['fixture requirement']}, '2026-12-07T00:00:00Z')
        tools = {tool.name: tool for tool in candidate.tools()}
        writable = self.bound['profile']['writable_files'][0]
        dependency = next(p for p in self.base if p not in self.bound['profile']['writable_files'])
        read = json.loads(tools['read_candidate'].invoke({'paths': [dependency]}))
        self.assertEqual(read['files'], {dependency: self.base[dependency].decode()})
        self.assertEqual(read['requirements'], {'criteria': ['fixture requirement']})
        before = candidate.snapshot()
        with self.assertRaisesRegex(queue.ScopeStop, 'write_outside_issue_scope'):
            tools['write_candidate'].invoke({'edits': {writable: 'allowed', dependency: 'forbidden'}})
        self.assertEqual(candidate.snapshot(), before)
        tools['write_candidate'].invoke({'edits': {writable: 'allowed'}})
        saved = candidate.snapshot()
        self.assertNotEqual(saved['tree'], before['tree'])
        restarted = QueueCandidate(self.packet, self.bound, self.base, self.modes,
            Recovery(self.recovery.path), {'criteria': ['fixture requirement']}, '2026-12-07T00:00:00Z')
        self.assertEqual(restarted.snapshot(), saved)
        self.assertEqual(restarted.files()[writable], b'allowed')

    def test_candidate_rebinding_is_a_durable_refusal_without_exposing_local_files(self):
        from tools.orbita_operator_candidate import QueueCandidate
        def open_candidate(requirements):
            return QueueCandidate(self.packet, self.bound, self.base, self.modes,
                Recovery(self.recovery.path), requirements, '2026-12-07T00:00:00Z')
        candidate = open_candidate({'criteria': ['original']})
        read, _ = candidate.tools()
        secret = Path(self.tmp.name) / 'secret.txt'
        secret.write_text('never expose this')
        for path in (str(secret), '../secret.txt', 'untracked.txt', str(self.recovery.path)):
            with self.subTest(path=path), self.assertRaisesRegex(queue.ScopeStop, 'read_outside_pinned_tree'):
                read.invoke({'paths': [path]})
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_candidate_binding_changed'):
            open_candidate({'criteria': ['changed']})
        # Returning the original inputs must not erase a recorded refusal.
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_candidate_binding_changed'):
            open_candidate({'criteria': ['original']})

    def test_role_cannot_add_delete_rename_or_change_file_mode(self):
        from tools.orbita_operator_candidate import QueueCandidate
        candidate = QueueCandidate(self.packet, self.bound, self.base, self.modes,
            self.recovery, {'criteria': ['fixture']}, '2026-12-07T00:00:00Z')
        _, write = candidate.tools()
        path = self.bound['profile']['writable_files'][0]
        before = candidate.snapshot()
        for edits in ({'new.txt': 'added'}, {path: None}, {path: ''},
                      {path: None, 'renamed.txt': 'renamed'},
                      {path: {'content': 'changed', 'mode': '100755'}}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                write.invoke({'edits': edits})
            self.assertEqual(candidate.snapshot(), before)
            self.assertEqual(candidate.files(), self.base)

    def save_grant(self):
        self.recovery.progress('queue-it-grant:' + self.digest, self.grant)
        self.recovery.progress('queue-it-review:' + self.digest, self.review)

    def commands(self, index=0):
        check = self.context['checks'][index]
        return ((check['cwd'], tuple(check['argv'])),)

    def test_candidate_cannot_change_build_files_modes_or_other_issue_scope(self):
        foreign = next(p for p in queue.profile_for(21)['writable_files'] if p not in queue.profile_for(20)['writable_files'])
        for candidate, modes in [(self.files | {'backend/pom.xml': b'changed'}, self.modes),
                (self.files | {foreign: b'changed'}, self.modes),
                (self.files, self.modes | {next(iter(self.files)): '100755'})]:
            with self.subTest(candidate=list(candidate)), self.assertRaises(queue.ScopeStop):
                policy.candidate_binding(self.packet, self.bound, self.base, candidate, modes)

    def test_grant_and_independent_exact_tree_review_are_both_required(self):
        for field, value in [('authorized', False), ('binding', 'x'), ('owner', 1),
                             ('expires_at', 0), ('issued_at', float('nan')), ('clock_id', 'other-boot')]:
            grant = self.grant | {field: value}
            with self.subTest(field=field), self.assertRaises(queue.ScopeStop):
                policy.admit(self.context, lambda: grant, lambda: self.review)
        for field, value in [('approved', False), ('independent', False), ('tests_preserved', False),
                ('binding', 'x'), ('reviewer_run', self.claim['run_id']), ('findings', ['unresolved']),
                ('skills_bundle', 'x'), ('role', 'implement')]:
            review = self.review | {field: value}
            with self.subTest(field=field), self.assertRaises(queue.ScopeStop):
                policy.admit(self.context, lambda: self.grant, lambda: review)

    def test_exact_capability_rechecks_revocation_and_target(self):
        admission = self.admission()
        admission.check(self.context['tree'], self.commands(), self.packet['runner_image'])
        for tree, commands, image in [('a' * 40, self.commands(), self.packet['runner_image']),
                (self.context['tree'], (('backend', ('sh',)),), self.packet['runner_image']),
                (self.context['tree'], self.commands(), 'sha256:' + 'f' * 64)]:
            with self.assertRaisesRegex(queue.ScopeStop, 'queue_it_target_changed'):
                admission.check(tree, commands, image)
        self.grant['authorized'] = False
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_it_admission_revoked'):
            admission.check(self.context['tree'], self.commands(), self.packet['runner_image'])

    def test_second_issue_inherits_merge_but_never_the_first_it_grant(self):
        first, second = self.packet['tasks']
        merged = 'e' * 40
        task = dict(repository=packet.REPOSITORY, issue_number=21, run_id=second['run'], ready=True)
        previous = dict(binding=dict(expected=dict(repository=packet.REPOSITORY, issue_number=20, base='main')),
            merge='merged', merge_commit=merged, next_action='dispatched', task=task,
            main_ci=dict(status='success', runs=[dict(head_sha=merged, event='push', head_branch='main',
                status='completed', conclusion='success')]),
            closeout=dict(complete=True, receipts=dict(criteria={}, comment={}, close={}),
                readback=dict(repository=packet.REPOSITORY, issue_number=20, main_sha=merged,
                    state='closed', state_reason='completed')))
        self.recovery.progress(first['run'], previous)
        self.recovery.next_task(first['run'], packet.REPOSITORY, [task], merged=True)
        claim = self.claim | dict(number=21, run_id=second['run'], claim_id=43)
        bound = queue.claim_profile(self.recovery, claim, repository=packet.REPOSITORY,
            revision=merged, tree=tree_id(self.files, self.modes), predecessor=first['run'])
        path = second['profile']['writable_files'][0]
        candidate = self.files | {path: b'class Second {}\n'}
        context = policy.candidate_binding(self.packet, bound, self.files, candidate, self.modes)
        self.assertEqual(context['base_revision'], merged)
        self.assertEqual(context['checks'], second['profile']['checks'])
        with self.assertRaisesRegex(queue.ScopeStop, 'queue_it_grant_invalid'):
            policy.admit(context, lambda: self.grant, lambda: self.review)
        self.grant['binding'] = self.review['binding'] = fingerprint(context)
        admitted = policy.admit(context, lambda: self.grant, lambda: self.review)
        check = context['checks'][0]
        admitted.check(context['tree'], ((check['cwd'], tuple(check['argv'])),), self.packet['runner_image'])

    def report(self, commands):
        directory, argv = commands[0]
        classes = [('failsafe-reports', p.removeprefix('backend/src/test/java/').removesuffix('.java').replace('/', '.'))
                   for p in self.files if p.endswith('IT.java')]
        classes += [('surefire-reports', p.rsplit('/', 1)[1][:-5]) for p in self.files if p.endswith('Test.java')]
        rows = [dict(kind=kind, name='TEST-' + name + '.xml', tests=1, failures=0, errors=0, skipped=0)
                for kind, name in classes]
        return dict(status='passed', tree=self.context['tree'], image=self.packet['runner_image'],
            tracked_inputs_unchanged=True, network='orbita-it-' + 'a' * 32, container='c' * 64,
            stages=[dict(directory=directory, command=list(argv), exit=0, missing_classes=[], test_reports=rows)])

    def test_disabled_or_unknown_stage_never_starts_runner(self):
        with patch.object(postgres, 'run_reviewed') as runner, self.assertRaisesRegex(queue.ScopeStop, 'permission_missing'):
            policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=None)
        runner.assert_not_called()
        self.save_grant()
        self.recovery.reserve_effect('queue-it-stage:' + self.digest + ':0', self.digest)
        with patch.object(postgres, 'run_reviewed') as runner, self.assertRaisesRegex(queue.ScopeStop, 'outcome_unknown'):
            policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=None)
        runner.assert_not_called()

    def test_revocation_during_stage_never_saves_a_reusable_receipt(self):
        self.save_grant()
        def revoked(commands):
            self.recovery.progress('queue-it-grant:' + self.digest, self.grant | {'authorized': False})
            return self.report(commands)
        with patch.object(postgres, 'run_reviewed', side_effect=lambda f, m, c, **kw: revoked(c)) as runner, \
                self.assertRaisesRegex(queue.ScopeStop, 'queue_it_admission_revoked'):
            policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=object())
        self.assertEqual(runner.call_count, 1)
        self.assertIsNone(self.recovery.progress('queue-it-stage:' + self.digest + ':0'))
        self.grant['expires_at'] += 1
        self.save_grant()
        with patch.object(postgres, 'run_reviewed') as runner, \
                self.assertRaisesRegex(queue.ScopeStop, 'queue_it_outcome_unknown'):
            policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=object())
        runner.assert_not_called()

    def test_saved_stages_cannot_transfer_to_renewed_grant_or_review(self):
        self.save_grant()
        policy.check_candidate(self.context, self.files, self.modes, self.recovery,
            deadline=None, runner=lambda f, m, c, **kw: self.report(c))
        for key, replacement in [('queue-it-grant:', self.grant | {'expires_at': self.grant['expires_at'] + 1}),
                                 ('queue-it-review:', self.review | {'reviewer_run': '4' * 32})]:
            self.save_grant()
            self.recovery.progress(key + self.digest, replacement)
            with self.subTest(key=key), patch.object(postgres, 'run_reviewed') as runner, \
                    self.assertRaisesRegex(queue.ScopeStop, 'queue_it_receipt_changed'):
                policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=None)
            runner.assert_not_called()

    def test_two_stages_keep_exact_tree_and_resume_without_reexecution(self):
        self.save_grant()
        calls = []
        def runner(files, modes, commands, *, deadline, admission):
            admission.check(tree_id(files, modes), commands, self.packet['runner_image'])
            calls.append(commands)
            return self.report(commands)
        first = policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=None, runner=runner)
        again = policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=None, runner=runner)
        self.assertEqual(first, again)
        self.assertEqual(calls, [self.commands(0), self.commands(1)])

    def test_failed_full_stage_keeps_targeted_receipt(self):
        self.save_grant()
        def runner(files, modes, commands, **kwargs):
            report = self.report(commands)
            if commands == self.commands(1):
                report['status'] = 'failed'
            return report
        with self.assertRaisesRegex(queue.ScopeStop, 'checks_unconfirmed'):
            policy.check_candidate(self.context, self.files, self.modes, self.recovery, deadline=None, runner=runner)
        self.assertEqual(self.recovery.progress('queue-it-stage:' + self.digest + ':0')['report']['status'], 'passed')
        self.assertEqual(self.recovery.progress('queue-it-stage:' + self.digest + ':1')['report']['status'], 'failed')

    def test_baseline_reproduction_requires_reviewed_exact_tree_and_actual_test_failure(self):
        self.context = policy.candidate_binding(self.packet, self.bound, self.base, self.base, self.modes)
        self.digest = fingerprint(self.context)
        self.grant['binding'] = self.review['binding'] = self.digest
        self.save_grant()
        calls = []
        def runner(files, modes, commands, **kwargs):
            calls.append(commands)
            report = self.report(commands)
            report['tree'] = self.context['tree']
            report['status'] = 'failed'
            report['stages'][0]['exit'] = 1
            report['stages'][0]['test_reports'][0]['failures'] = 1
            return report
        result = policy.check_candidate(self.context, self.base, self.modes, self.recovery,
            deadline=None, runner=runner, baseline_reproduction=True)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(len(result['reports']), 1)
        self.assertEqual(calls, [self.commands(0)])

    def test_reproduction_cannot_accept_process_error_or_changed_candidate(self):
        self.save_grant()
        with self.assertRaisesRegex(queue.ScopeStop, 'reproduction_not_baseline'):
            policy.check_candidate(self.context, self.files, self.modes, self.recovery,
                deadline=None, runner=lambda *a, **k: self.fail('must not run'), baseline_reproduction=True)
        context = policy.candidate_binding(self.packet, self.bound, self.base, self.base, self.modes)
        digest = fingerprint(context)
        self.recovery.progress('queue-it-grant:' + digest, self.grant | {'binding': digest})
        self.recovery.progress('queue-it-review:' + digest, self.review | {'binding': digest})
        report = self.report(self.commands(0)) | dict(tree=context['tree'], status='failed')
        report['stages'][0].update(exit=1, test_reports=['invalid transport record'])
        with self.assertRaisesRegex(queue.ScopeStop, 'checks_unconfirmed'):
            policy.check_candidate(context, self.base, self.modes, self.recovery,
                deadline=None, runner=lambda *a, **k: report, baseline_reproduction=True)

    def test_engine_cannot_start_with_changed_dependency_images(self):
        admission = self.admission()
        from types import SimpleNamespace
        with patch.object(policy.ITAdmission, 'deadline', return_value=None), \
                patch.object(postgres, 'docker_command', return_value=SimpleNamespace(stdout=b'sha256:wrong')) as docker, \
                patch.object(postgres, 'it_engine') as engine, self.assertRaisesRegex(ValueError, 'dependency image changed'):
            postgres.run_reviewed(self.files, self.modes, self.commands(), deadline=None, admission=admission)
        engine.assert_not_called()
        self.assertEqual(docker.call_count, 1)

    def test_broker_accepts_only_reviewed_candidate_and_passes_capability_to_runner(self):
        admission = self.admission()
        from types import SimpleNamespace
        observed = []
        def command(deadline, *args, **kwargs):
            observed.append(args)
            if args[:2] == ('image', 'save'):
                Path(args[3]).write_bytes(b'synthetic image archive')
            return SimpleNamespace(stdout=('sha256:' + 'b' * 64).encode())
        @contextmanager
        def engine(*args, **kwargs):
            yield 'orbita-it-' + 'a' * 32
        with patch.object(policy.ITAdmission, 'deadline', return_value=None), \
                patch.object(postgres, 'docker_command', side_effect=command), \
                patch.object(postgres, 'it_engine', side_effect=engine), \
                patch.object(postgres, 'run', return_value=self.report(self.commands())) as runner:
            report = postgres.run_reviewed(self.files, self.modes, self.commands(), deadline=None, admission=admission)
        self.assertEqual(report['tree'], self.context['tree'])
        self.assertIs(runner.call_args.kwargs['admission'], admission)
        self.assertEqual(sum(args[:2] == ('image', 'inspect') for args in observed), 6)

    def test_packet_stage_uses_checkpoint_scope_and_disabled_check_stops_before_engine(self):
        self.recovery.progress('profile:' + self.claim['run_id'], dict(claim=self.claim, claim_profile=self.bound,
            binding=dict(profile=dict(repo=packet.REPOSITORY), revision=queue.REVISION)))
        packet_path = Path(self.tmp.name) / 'packet.json'
        packet_path.write_text(json.dumps(dict(packet=self.packet, digest=fingerprint(self.packet))))
        for action in ('stage', 'check'):
            with patch('tools.orbita_runner.export_tree', return_value=(self.base, self.modes, self.bound['tree'])), \
                    patch.object(packet, 'local_revision', return_value=self.packet['operator_commit']), \
                    patch('tools.orbita_pilot_worker.RunnerDeadline.after', return_value=None), \
                    patch.object(postgres, 'docker_command') as docker, redirect_stdout(StringIO()) as out:
                code = operator.main(['queue-offline', action, '--issue', '20', '--repository', 'fixture',
                    '--controller-state', str(self.recovery.path), '--run', self.claim['run_id'],
                    '--packet', str(packet_path)])
            docker.assert_not_called()
            result = json.loads(out.getvalue())
            if action == 'stage':
                self.assertEqual(code, 0)
                self.assertEqual(result['it_binding']['base_revision'], queue.REVISION)
                self.assertEqual(result['it_status'], 'grant_and_review_required')
            else:
                self.assertEqual((code, result['reason']), (1, 'queue_it_permission_missing'))
