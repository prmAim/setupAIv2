"""Criteria evidence at the operator's public completion boundary."""
import unittest
import json

from tools.orbita_queue_evidence import evaluate, matrix
from tools.orbita_operator_queue import ScopeStop


class EvidenceTests(unittest.TestCase):
    def test_historical_pass_requires_unchanged_code_dependencies_and_tests(self):
        from hashlib import sha256
        rows = matrix(20)
        binding = dict(repository='prmAim/orbita', issue=20, head='a' * 40,
                       tree='b' * 40, merge_sha='c' * 40, criteria='d' * 64)
        files = {'src/order.java': b'code', 'pom.xml': b'deps', 'test/order.java': b'test'}
        history = {'a191_buy_sell': dict(repository=binding['repository'], issue=20,
            criterion='20.2', observation='a191_buy_sell', tree='e' * 40,
            status='passed', scope='synthetic', urls=['https://example.invalid/a191'],
            coverage_complete=True, inputs={kind: {path: sha256(files[path]).hexdigest()}
                for kind, path in zip(('code', 'dependencies', 'tests'), files)})}
        observations = {name: dict(binding=binding, status='passed', scope='synthetic',
            urls=['https://example.invalid/' + name]) for row in rows for name in row['observations']
            if name != 'a191_buy_sell'}
        proof = evaluate(rows, binding, observations, history=history, files=files)[rows[1]['criterion']]
        self.assertTrue(proof['met'])
        self.assertEqual(proof['history']['a191_buy_sell']['applicability'], 'applicable')
        self.assertEqual(proof['accepted'], rows[1]['accepted'])
        absent = evaluate(rows, binding, observations | {'a191_buy_sell': None},
                          history=history, files=files)[rows[1]['criterion']]
        self.assertTrue(absent['met'])
        self.assertNotIn('current verification:', absent['details'])
        absent_changed = evaluate(rows, binding, observations | {'a191_buy_sell': None},
            history=history, files=files | {'pom.xml': b'changed'})[rows[1]['criterion']]
        self.assertFalse(absent_changed['met'])
        self.assertIn('current verification required', absent_changed['remainder'])
        failed_current = observations | {'a191_buy_sell': dict(binding=binding, status='failed',
            scope='synthetic', urls=['https://example.invalid/new-failure'])}
        self.assertFalse(evaluate(rows, binding, failed_current, history=history,
                                  files=files)[rows[1]['criterion']]['met'])
        self.assertIn('current verification: failed', evaluate(rows, binding, failed_current,
            history=history, files=files)[rows[1]['criterion']]['details'])
        for path in files:
            with self.subTest(changed=path):
                changed = evaluate(rows, binding, observations, history=history,
                                   files=files | {path: b'changed'})[rows[1]['criterion']]
                self.assertFalse(changed['met'])
                self.assertEqual(changed['history']['a191_buy_sell']['applicability'], 'changed')
                self.assertIn('current verification required', changed['remainder'])
        for update in (dict(coverage_complete=False), dict(inputs={}), dict(status='failed'),
                       dict(scope='model'), dict(urls=[])):
            with self.subTest(unknown=update):
                uncertain = {'a191_buy_sell': history['a191_buy_sell'] | update}
                self.assertFalse(evaluate(rows, binding, observations, history=uncertain,
                                          files=files)[rows[1]['criterion']]['met'])
        for field, value in dict(repository='foreign/repo', issue=21, criterion='20.3',
                                 observation='other').items():
            with self.subTest(foreign=field), self.assertRaisesRegex(ScopeStop, 'queue_history_binding_changed'):
                evaluate(rows, binding, observations,
                         history={'a191_buy_sell': history['a191_buy_sell'] | {field: value}}, files=files)

    def test_publication_rejects_missing_full_integration_class(self):
        from tools.orbita_operator_packet import packet_for
        from tools.orbita_queue_publication import QueuePublicationProfile
        from tools.cycle_recovery import canonical, fingerprint
        from tools.verify_orbita_postgres import IMAGES
        packet = packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                            dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
        task = packet['tasks'][0]
        profile = QueuePublicationProfile(packet['initial_revision'], packet['initial_tree'],
                                          canonical(packet), packet['runner_image'])
        files = task['profile']['writable_files']
        records = [dict(kind='failsafe-reports' if p.endswith('IT.java') else 'surefire-reports',
            name='TEST-' + p.removeprefix('backend/src/test/java/').removesuffix('.java').replace('/', '.') + '.xml',
            tests=1, failures=0, errors=0, skipped=0) for p in files
            if p.startswith('backend/src/test/java/') and p.endswith(('Test.java', 'IT.java'))]
        tree = 'e' * 40
        context = dict(packet=fingerprint(packet), tree=tree, base_tree=profile.project_tree,
            base_revision=profile.revision, claim=dict(repo=packet['repository'], number=20,
            run_id=task['run'], owner=packet['owner']), checks=task['profile']['checks'], runner_image=profile.image)
        reports = [dict(status='passed', tree=tree, image=profile.image, tracked_inputs_unchanged=True,
            stages=[dict(directory=c['cwd'], command=c['argv'], exit=0, missing_classes=[], test_reports=records)])
            for c in context['checks']]
        proof = dict(full=dict(status='passed', binding=fingerprint(context), context=context, reports=reports))
        self.assertTrue(profile.publication_evidence(json.loads(json.dumps(proof)), tree, files))
        with self.assertRaisesRegex(ValueError, 'queue_publication_coverage_incomplete'):
            profile.publication_evidence(proof, tree, files + ['backend/src/test/java/example/OmittedIT.java'])

    def test_only_current_observed_passes_can_complete_synthetic_criteria(self):
        rows = matrix(20)
        binding = dict(repository='prmAim/orbita', issue=20, head='a' * 40,
                       tree='b' * 40, merge_sha='c' * 40, criteria='d' * 64)
        observations = {name: dict(binding=binding, status='passed', scope='synthetic',
            urls=['https://example.invalid/' + name]) for row in rows for name in row['observations']}
        self.assertTrue(all(p['met'] for p in evaluate(rows, binding, observations).values()))
        for update in (dict(status='unknown'), dict(status='failed'), dict(scope='model'), dict(scope='live'), dict(urls=[])):
            with self.subTest(update=update):
                changed = observations | {'resource_windows': observations['resource_windows'] | update}
                proof = evaluate(rows, binding, changed)[rows[0]['criterion']]
                self.assertFalse(proof['met'])
                self.assertIn('resource_windows', proof['remainder'])
        self.assertEqual(len(matrix(21)), 3)
        self.assertTrue(rows[1]['accepted'])

    def test_foreign_or_stale_observation_is_rejected_not_counted(self):
        rows = matrix(20)
        binding = dict(repository='prmAim/orbita', issue=20, head='a' * 40,
                       tree='b' * 40, merge_sha='c' * 40, criteria='d' * 64)
        for field, value in dict(repository='foreign/repo', issue=21, head='f' * 40,
                                 tree='f' * 40, merge_sha='f' * 40, criteria='f' * 64).items():
            with self.subTest(field=field):
                observations = {'resource_windows': dict(binding=binding | {field: value},
                    status='passed', scope='synthetic', urls=['https://example.invalid/observation'])}
                with self.assertRaisesRegex(ScopeStop, 'queue_evidence_binding_changed'):
                    evaluate(rows, binding, observations)

    def test_general_green_cannot_fill_missing_criterion_evidence(self):
        rows = matrix(20)
        binding = dict(repository='prmAim/orbita', issue=20, head='a' * 40,
                       tree='b' * 40, merge_sha='c' * 40, criteria='d' * 64)
        result = evaluate(rows, binding, dict(status='GREEN', model_approved=True))
        self.assertEqual(len(result), 3)
        self.assertTrue(all(not proof['met'] for proof in result.values()))
        self.assertIn('resource_windows', result[rows[0]['criterion']]['remainder'])


if __name__ == '__main__':
    unittest.main()
