"""Public profile entry point, without native/runtime imports or live adapters."""
from pathlib import Path
import tempfile
import sys
import unittest
from types import SimpleNamespace

from tools.cycle_recovery import Recovery
from test_claim import Remote, PROFILE, RUN


@unittest.skipUnless(sys.platform == 'linux', 'Profile execution uses Linux fcntl locking')
class ProfileCycleTests(unittest.TestCase):
    def test_missing_candidate_runner_blocks_before_claim_or_model(self):
        from tools.profile_cycle import ProfileCycle
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            remote = Remote(root)
            cycle = ProfileCycle(Recovery(root / 'state.sqlite'), 'example', PROFILE,
                revision='a' * 40, policy=dict(merge=False), owner=123,
                github=remote.read, post=remote.post, claim_state=root,
                execution_state=root, project=SimpleNamespace(candidate_runner=False))
            result = cycle.run(RUN)
            self.assertEqual(result['stop_reason'], 'candidate_runner_unavailable')
            self.assertEqual(remote.log(), [])
