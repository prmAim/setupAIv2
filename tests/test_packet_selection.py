import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_claim import PROFILE, Remote, RUN
from tools import claim_issue
from tools.cycle_recovery import fingerprint
from tools.select_issue import select


class PacketSelection(unittest.TestCase):
    def setUp(self):
        self.make_remote()

    def make_remote(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote = Remote(self.root)
        self.remote.issue.update(number=64, node_id='I_64')
        self.posts = []
        self.target = claim_issue.PacketIssue(64,'I_64',fingerprint(''))

    def github(self, args):
        path = args[-1]
        if '/issues?' in path:
            return [[self.remote.issue | dict(number=n, node_id=f'I_{n}', comments=0) for n in (64,20)]]
        if path.endswith('/64'):
            return self.remote.issue | dict(comments=len(self.remote.log()))
        return self.remote.read(args)

    def preview(self):
        return self.target.read(self.github, PROFILE, 123)

    def test_same_snapshot_two_selections_before_grant(self):
        self.assertEqual(select(['example'], {'example':PROFILE}, self.github)['number'],20)
        self.assertTrue(self.preview())
        self.assertEqual(self.remote.log(),[])

    def test_preview_uses_packet_and_has_only_read_dependencies(self):
        from tools import orbita_operator as operator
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
            self.assertEqual([c.kwargs for c in packet_reader.call_args_list],[dict(authorized=False)]*3)
            self.assertEqual(reads.call_args.args[1],'GET')
            self.assertEqual(self.remote.log(),[])

    def test_revoked_disabled_packet_stops_after_token_owner_read(self):
        from tools import orbita_operator as op
        packet = dict(owner=123)
        key = self.root/'token'
        key.write_text('fixture')
        with (patch.object(op,'checked_packet',side_effect=[packet,packet,{}]),
              patch.object(op.cycle_closeout_https,'_request',return_value=dict(type='User',id=123)) as transport):
            with self.assertRaisesRegex(op.PilotStop,'orbita_scope_changed'):
                op.preview_selection(self.root,RUN,key)
            transport.assert_called_once_with('fixture','GET','user',None)

    def test_claim_transport_stops_if_window_expires_during_last_comments_read(self):
        from tools import orbita_operator as op
        from unittest.mock import Mock
        guard = Mock(side_effect=[True,op.PilotStop('pilot_deadline_exceeded')])
        with patch.object(op.cycle_closeout_https,'_request',return_value=[]) as transport:
            github = op.OperatorGitHub(op.guarded_github('fixture',guard),123)
            with self.assertRaisesRegex(op.PilotStop,'pilot_deadline_exceeded'):
                github.claim('prmAim/orbita',64,'fixture claim')
            self.assertEqual([c.args[1] for c in transport.call_args_list],['GET'])

    def test_file_preflight_requires_matching_disabled_packet_and_explicit_mode(self):
        from tools import orbita_operator as op
        sample = dict(live_authorized=False, issue_claimed=False, selection_mode='packet_issue',
            setupai_commit='a'*40, candidate_runtime_image='sha256:'+'b'*64,
            body_digest='7efe9f46a543109aa083c28af0c324817afc7f94d34427a1f8f307b6882ec600', criteria=['fixture'],
            branch_format='setupai/64-<run_id>', repository=op.PROFILE.repo, issue_number=64,
            owner=35400207, repository_id=1450352775, issue_node_id='I_kwDOVnKgh88AAAABk1f3UQ',
            base=op.PROFILE.revision, tree=op.PROFILE.project_tree, runner_image=op.PROFILE.image,
            paths=list(op.PATHS), prior_runner_tree=op.CI_WATCHER_TREE, next_issue_enabled=False,
            max_repairs=2, total_seconds=3600, ci_seconds=1800, full_check_commands=op.COMMANDS,
            pr_required_checks=list(op.CHECKS), integration_id=15368,
            main_ci={'411235444':'.github/workflows/ci.yml','420351990':'.github/workflows/java.yml'})
        with patch.object(op,'CRITERIA_DIGEST',fingerprint(['fixture'])):
            for case in ['disabled','legacy','stale','enabled_grant','enabled_snapshot']:
                with self.subTest(case=case):
                    packet = sample.copy()
                    if case == 'legacy':
                        del packet['selection_mode']
                    packet['live_authorized'] = case == 'enabled_snapshot'
                    grant = dict(run=RUN,authorized=case=='enabled_grant',
                                 packet='old' if case=='stale' else fingerprint(packet))
                    (self.root/'snapshot.json').write_text(json.dumps(packet))
                    (self.root/'approval.json').write_text(json.dumps(grant))
                    if case == 'disabled':
                        self.assertEqual(op.checked_packet(self.root,RUN,authorized=False)['issue_number'],64)
                    else:
                        with self.assertRaises(op.PilotStop):
                            op.checked_packet(self.root,RUN,authorized=False)
                    with self.assertRaises(op.PilotStop):
                        op.granted_packet(self.root,RUN)
            closed = sample | dict(issue_claimed=True, setupai_commit=op.resume.SOURCE_SHA)
            active = closed | dict(new_window=True, live_authorized=True)
            (self.root/'snapshot.json').write_text(json.dumps(active))
            with patch.object(op.resume, 'PACKET_DIGEST', fingerprint(closed)):
                for signed in (closed | dict(live_authorized=True), active):
                    grant = dict(run=op.resume.RUN, authorized=True, packet=fingerprint(signed))
                    (self.root/'approval.json').write_text(json.dumps(grant))
                    if signed == active:
                        self.assertEqual(fingerprint(op.granted_packet(self.root,op.resume.RUN)), fingerprint(active))
                    else:
                        with self.assertRaises(op.PilotStop):
                            op.granted_packet(self.root,op.resume.RUN)

    @unittest.skipUnless(os.name == 'posix','Linux claim journal')
    def test_changed_target_stops_before_intent_and_post(self):
        for mutation, reason in [('labels','issue_not_ready'),('blocker','issue_blocked'),
                                 ('identity','packet_issue_identity_changed'),('body','packet_issue_body_changed'),('comment','foreign_comment')]:
            with self.subTest(mutation=mutation):
                self.make_remote()
                self.assertTrue(self.preview())
                state = self.root/'claims'
                state.mkdir()
                if mutation == 'labels':
                    self.remote.issue['labels'] = []
                elif mutation == 'identity':
                    self.remote.issue['node_id'] = 'I_other'
                elif mutation == 'body':
                    self.remote.issue['body'] = 'new text'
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
                    result = claim_issue.resume_or_claim('example',RUN,expected_number=64,packet_issue=self.target,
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
            return claim_issue.resume_or_claim('example',RUN,expected_number=64,packet_issue=self.target,
                profile=PROFILE, github=self.github, post=post, approved_repo=PROFILE['repo'],owner=123,state=state)
        self.assertTrue(self.preview())
        self.assertEqual(claim()['phase'],'write_unconfirmed')
        self.assertEqual(claim()['status'],'verified_only')
        self.assertEqual(self.posts,[64])
