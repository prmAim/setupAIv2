import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_claim import PROFILE, Remote, RUN
from tools import claim_issue
from tools.select_issue import select


class PacketSelection(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote = Remote(self.root)
        self.remote.issue.update(number=64, node_id='I_64')
        self.posts = []

    def github(self, args):
        path = args[-1]
        if '/issues?' in path:
            return [[self.remote.issue | dict(number=n, node_id=f'I_{n}', comments=0) for n in (64,20)]]
        if path.endswith('/64'):
            return self.remote.issue | dict(comments=len(self.remote.log()))
        return self.remote.read(args)

    def preview(self):
        return claim_issue.read_packet_issue(self.github, PROFILE, 64, 'I_64', 123)

    def test_same_snapshot_two_selections_before_grant(self):
        self.assertEqual(select(['example'], {'example':PROFILE}, self.github)['number'],20)
        self.assertTrue(self.preview())
        self.assertEqual(self.remote.log(),[])

    def test_preview_uses_packet_and_has_only_read_dependencies(self):
        from tools import orbita_operator as operator
        from tools.cycle_recovery import fingerprint
        packet = dict(repository=PROFILE['repo'], issue_number=64, issue_node_id='I_64',
                      owner=123, repository_id=12, body_digest=fingerprint(''))
        key = self.root/'fixture-token'
        key.write_text('offline')
        with (patch.object(operator,'checked_packet',return_value=packet) as packet_reader,
              patch.object(operator.cycle_closeout_https,'verify_token_owner'),
              patch.object(operator.cycle_closeout_https,'_request',return_value={'id':12,'full_name':PROFILE['repo']}) as reads,
              patch.object(operator,'OperatorGitHub') as source):
            source.return_value.read = self.github
            receipt = operator.preview_selection(self.root,RUN,key)
            self.assertEqual(receipt['number'],64)
            self.assertFalse(receipt['authorized'])
            self.assertEqual(receipt['packet'],fingerprint(packet))
            self.assertEqual([c.kwargs for c in packet_reader.call_args_list],[dict(authorized=False)]*2)
            self.assertEqual(reads.call_args.args[1],'GET')
            self.assertEqual(self.remote.log(),[])

    @unittest.skipUnless(os.name == 'posix','Linux claim journal')
    def test_changed_target_stops_before_intent_and_post(self):
        for mutation, reason in [('labels','issue_not_ready'),('blocker','issue_blocked'),
                                 ('identity','packet_issue_identity_changed'),('comment','foreign_comment')]:
            with self.subTest(mutation=mutation):
                self.setUp()
                self.assertTrue(self.preview())
                state = self.root/'claims'
                state.mkdir()
                if mutation == 'labels':
                    self.remote.issue['labels'] = []
                elif mutation == 'identity':
                    self.remote.issue['node_id'] = 'I_other'
                elif mutation == 'comment':
                    row=dict(id=1,user={'id':999},body='untrusted')
                    (self.root/'posts').write_text(json.dumps(row)+'\n')
                else:
                    self.remote.issue['issue_dependencies_summary'] = dict(total_blocked_by=1, blocked_by=1)
                def github(args):
                    if mutation == 'blocker' and '/blocked_by?' in args[-1]:
                        return [[{'state':'open'}]]
                    return self.github(args)
                with patch.object(self.remote,'post') as post:
                    result = claim_issue.resume_or_claim('example',RUN,expected_number=64,packet_node_id='I_64',
                        profile=PROFILE,github=github,post=post,approved_repo=PROFILE['repo'],owner=123,state=state)
                    self.assertEqual(result.get('reason',result['status']),reason)
                    self.assertEqual(list(state.iterdir()),[])
                    post.assert_not_called()

    @unittest.skipUnless(os.name == 'posix','Linux claim journal')
    def test_same_selection_at_claim_and_on_lost_response(self):
        state = self.root/'claims'
        state.mkdir()
        def post(repo, number, body):
            self.posts.append(number)
            self.remote.post(repo,19,body)
            raise ConnectionError('lost response')
        def claim():
            return claim_issue.resume_or_claim('example',RUN,expected_number=64,packet_node_id='I_64',
                profile=PROFILE, github=self.github, post=post, approved_repo=PROFILE['repo'],owner=123,state=state)
        self.assertTrue(self.preview())
        self.assertEqual(claim()['phase'],'write_unconfirmed')
        self.assertEqual(claim()['status'],'verified_only')
        self.assertEqual(self.posts,[64])
