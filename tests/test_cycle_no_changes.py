"""Completion at verified main through the shared controller, without a merge."""
import tempfile
import unittest
import copy
from pathlib import Path

from tools.cycle_ci import MainCI
from tools.cycle_closeout import IssueCloseout
from tools.cycle_recovery import Recovery, finish_cycle, completion_ready, fingerprint
from tests.test_cycle_closeout import GOAL, EXPECTED, EVIDENCE, IssueRemote
from tests.test_cycle_ci import MERGE_SHA, Transport, workflow


class NoChangesTests(unittest.TestCase):
    def test_partial_report_does_not_claim_completion(self):
        remote = IssueRemote()
        expected = {k: v for k, v in EXPECTED.items() if k != 'pr'} | dict(head=MERGE_SHA)
        evidence = copy.deepcopy(EVIDENCE)
        evidence['regression'].update(met=False, remainder='missing observation')
        ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Transport([workflow()]))
        with tempfile.TemporaryDirectory() as tmp:
            result = finish_cycle(Recovery(Path(tmp) / 'state.sqlite'), 'run', expected, None,
                lambda _: True, [], budget=1, ci=ci, now=10, no_changes=True,
                closeout=IssueCloseout(GOAL, evidence, remote, lambda: True, owner=123))
            self.assertFalse(result['closeout']['complete'])
            self.assertEqual(remote.effects, ['comment'])
            self.assertNotIn('Completed', remote.comments[0])
            self.assertIn('missing observation', remote.comments[0])

    def test_verified_main_closes_once_without_a_merge_identity(self):
        remote = IssueRemote()
        expected = {k: v for k, v in EXPECTED.items() if k != 'pr'} | dict(head=MERGE_SHA)
        ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, Transport([workflow()]))
        class ReviewedCloseout(IssueCloseout):
            def finish(self, recovery, identity, progress):
                receipt = dict(binding=dict(repository=GOAL['repository'], issue=1, head=MERGE_SHA,
                    tree=expected['tree'], main_sha=MERGE_SHA), evidence=EVIDENCE)
                progress['result_verification'] = dict(receipt=receipt, review=dict(binding=fingerprint(receipt),
                    approved=True, independent=True, reviewer='fixture-reviewer', findings=[]))
                return super().finish(recovery, identity, progress)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            def run():
                return finish_cycle(Recovery(path), 'run', expected, None, lambda _: True, [],
                    budget=1, ci=ci, now=10, no_changes=True,
                    closeout=ReviewedCloseout(GOAL, EVIDENCE, remote, lambda: True, owner=123))
            first = run()
            self.assertEqual(first['next_action'], 'closeout_confirmed')
            self.assertEqual(first['outcome'], 'no_changes')
            self.assertEqual(first['verified_main'], MERGE_SHA)
            self.assertNotIn('merge_commit', first)
            self.assertNotIn('merge_commit', first['closeout']['prepared'])
            self.assertTrue(completion_ready(first))
            unreviewed = copy.deepcopy(first)
            unreviewed.pop('result_verification')
            self.assertFalse(completion_ready(unreviewed))
            incomplete = copy.deepcopy(first)
            incomplete['binding']['ci']['workflows']['99'] = '.github/workflows/other.yml'
            self.assertFalse(completion_ready(incomplete))
            self.assertEqual(run(), first)
            self.assertEqual(remote.effects, ['comment', 'close'])
            self.assertIn('without changes', remote.comments[0])
            self.assertNotIn('/pull/', remote.comments[0])


if __name__ == '__main__':
    unittest.main()
