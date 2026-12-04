"""Offline review authorization boundary, with no worker credentials."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.cycle_recovery import fingerprint


class ScopedReviewTests(unittest.TestCase):
    def test_grant_is_bound_to_one_window_and_one_input(self):
        from tools.orbita_review_worker import read_grant, INPUT_DIGEST
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'approval.json'
            grant = dict(authorized=True, packet=INPUT_DIGEST, action='review-published',
                         start=1000, expires=4600, worker_commit='b'*40)
            def read(value, now=1000):
                path.write_text(json.dumps(value))
                return read_grant(path, now=now, revision='b'*40)
            self.assertEqual(read(grant), fingerprint(grant))
            for updates in [dict(authorized=1),dict(authorized=False),dict(packet='different'),
                            dict(action='implement'),dict(expires=4601),dict(start=True),dict(worker_commit='a'*40)]:
                with self.assertRaises(PermissionError):
                    read(grant | updates)
            for now in [999,4600]:
                with self.assertRaises(PermissionError):
                    read(grant, now)

    def test_context_substitution_stops_before_model(self):
        from tools.orbita_review_worker import valid_invocation
        ctx = dict(phase='review-published', repository='prmAim/orbita', issue_number=64,
                   pr=65, head='9d9a2a5e463dadacea04c57231fa346629ce7533', criteria=['fixture'])
        from unittest.mock import patch
        with patch('tools.orbita_review_worker.CONTEXT_DIGEST', fingerprint(ctx)):
            self.assertTrue(valid_invocation('review-published','code-review',ctx,[]))
            for role, skill, other, tools in [('implement','code-review',ctx,[]),
                    ('review-published','implement',ctx,[]),('review-published','code-review',ctx,['writer']),
                    ('review-published','code-review',ctx | dict(pr=66),[]),
                    ('review-published','code-review',ctx | dict(head='a'*40),[])]:
                self.assertFalse(valid_invocation(role,skill,other,tools))
