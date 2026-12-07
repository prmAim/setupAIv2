"""Criteria evidence at the operator's public completion boundary."""
import unittest

from tools.orbita_queue_evidence import evaluate, matrix
from tools.orbita_operator_queue import ScopeStop


class EvidenceTests(unittest.TestCase):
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
