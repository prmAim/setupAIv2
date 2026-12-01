"""Ownership after publication is distinct from initial queue eligibility."""
import tempfile
import json
from pathlib import Path
import unittest

from test_claim import Remote, RUN


class Ownership(unittest.TestCase):
    def test_closed_issue_keeps_original_ownership_without_another_post(self):
        from tools.claim_issue import verify_owned_claim
        with tempfile.TemporaryDirectory() as folder:
            remote = Remote(Path(folder))
            marker = f'<!-- setupai:claim v1 owner/project#19 {RUN} 123 -->'
            remote.post('owner/project', 19, marker)
            remote.issue.update(state='closed', assignees=[dict(id=123)])
            claim = dict(repo='owner/project', number=19, run_id=RUN, owner=123, claim_id=42)
            self.assertEqual(verify_owned_claim(claim, remote.read), 42)
            self.assertEqual(len(remote.log()), 1)

    def test_tampered_duplicate_missing_and_unstable_marker_revoke_ownership(self):
        from tools.claim_issue import verify_owned_claim
        from tools.select_issue import Diagnostic
        with tempfile.TemporaryDirectory() as folder:
            remote = Remote(Path(folder))
            marker = f'<!-- setupai:claim v1 owner/project#19 {RUN} 123 -->'
            row = remote.post('owner/project', 19, marker)
            claim = dict(repo='owner/project', number=19, run_id=RUN, owner=123, claim_id=42)
            for rows in ([], [row | dict(updated_at='edited')], [row, row | dict(id=43)],
                         [row | dict(user=dict(type='User', id=124))], [row | dict(id=43)]):
                with self.subTest(rows=rows):
                    (Path(folder) / 'posts').write_text(''.join(json.dumps(r) + '\n' for r in rows))
                    with self.assertRaises(Diagnostic):
                        verify_owned_claim(claim, remote.read)
            (Path(folder) / 'posts').write_text(json.dumps(row) + '\n')
            count = 0
            def unstable(args):
                nonlocal count
                result = remote.read(args)
                if args[-1].endswith('/19'):
                    count += 1
                    result['updated_at'] = count
                return result
            with self.assertRaises(Diagnostic):
                verify_owned_claim(claim, unstable)
