import json
import unittest

from tools.draft_github import GitHubDrafts
from tools.project_gate import tree_id


class TwoFilePublicationTests(unittest.TestCase):
    def test_publisher_reconstructs_exact_two_file_tree(self):
        from tools.draft_orbita import OrbitaProfile, PATHS
        base = {name: b'old\n' for name in PATHS} | {'backend/mvnw': b'wrapper'}
        modes = {name: '100644' for name in base} | {'backend/mvnw': '100755'}
        candidate = base | {name: name.encode() for name in PATHS}
        tested = tree_id(candidate, modes)
        profile = OrbitaProfile('a' * 40, tree_id(base, modes))
        publisher = GitHubDrafts(profile, None, None)
        packed = profile.pack(base, candidate, modes, tested)
        payload = publisher.orbita_tree_payload(packed)
        self.assertEqual(payload['base_tree'], tree_id(base, modes))
        self.assertEqual([row['path'] for row in payload['tree']], list(PATHS))
        rebuilt = base | {row['path']: row['content'].encode() for row in payload['tree']}
        self.assertEqual(tree_id(rebuilt, modes), tested)
        for changed in (base, candidate | {'backend/mvnw': b'changed'}, candidate | {'extra': b'new'}):
            with self.assertRaises(ValueError):
                profile.pack(base, changed, modes, tested)
        with self.assertRaises(ValueError):
            profile.pack(base, candidate, modes | {'backend/mvnw': '100644'}, tested)

    def test_remote_tree_mismatch_stops_before_commit_and_ref(self):
        from unittest.mock import Mock
        from tools.draft_orbita import OrbitaProfile, PATHS
        profile = OrbitaProfile('a' * 40, 'b' * 40)
        publisher = GitHubDrafts(profile, None, None)
        publisher._request = Mock(side_effect=[
            dict(sha=profile.revision, tree=dict(sha=profile.project_tree)),
            dict(sha='c' * 40)])
        with self.assertRaisesRegex(ValueError, 'unknown tree'):
            publisher.prepare(dict(repo=profile.repo), profile,
                              json.dumps(dict.fromkeys(PATHS, 'new')).encode(), tested_tree='d' * 40)
        self.assertEqual([c.args[0] for c in publisher._request.call_args_list],
                         ['git/commits/' + profile.revision, 'git/trees'])

    def test_runner_proof_gates_publication_before_any_remote_request(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        import sqlite3
        from contextlib import closing
        from tools.draft import Draft
        from tools.draft_orbita import OrbitaProfile, PATHS, REGRESSION
        from tools.orbita_runner import COMMANDS
        base = dict.fromkeys(PATHS, b'old') | {'backend/src/test/java/p/PilotIT.java': b'class PilotIT {}'}
        files = base | dict.fromkeys(PATHS, b'new')
        modes = dict.fromkeys(base, '100644')
        tree = tree_id(files, modes)
        profile = OrbitaProfile('a' * 40, tree_id(base, modes))
        def evidence(commands):
            return dict(status='passed', tree=tree, image=profile.image, container='f' * 64,
                        tracked_inputs_unchanged=True, network='none',
                        stages=[dict(directory=d, command=list(argv), exit=0, missing_classes=[],
                            test_reports=[dict(kind='surefire-reports', name='TEST-'+name+'.xml', tests=1,
                                               failures=0, errors=0, skipped=0)
                                          for arg in argv if arg.startswith('-Dtest=') for name in arg[7:].split(',')])
                                for d, argv in commands])
        with TemporaryDirectory() as tmp:
            publisher = GitHubDrafts(profile, None, None)
            publisher._request = Mock(side_effect=AssertionError('unexpected GitHub call'))
            draft = Draft(profile, None, None, None, publisher, Path(tmp) / 'journal.db')
            runs = dict(regression=evidence(REGRESSION), build=evidence(COMMANDS[:-1]))
            engineering = dict(tree=tree, pr_body='Reviewed', checks=[dict(evidence=runs)])
            claim = dict(repo=profile.repo, number=1, run_id='e'*32, owner=123, claim_id=42)
            def invoke():
                return draft.with_candidate(base, files, modes, engineering)(claim, {}, lambda: True)
            self.assertEqual(invoke()['status'], 'full_checks_required')
            runs['regression']['tree'] = '9' * 40
            self.assertNotEqual(invoke()['status'], 'full_checks_required')
            self.assertFalse(draft.journal.exists())
            publisher._request.assert_not_called()

            runs['regression']['tree'] = tree
            full = evidence(COMMANDS)
            full['network'] = 'orbita-it-' + 'a' * 32
            full['stages'][-1]['test_reports'] = [
                dict(kind='surefire-reports', name='TEST-p.Unit.xml', tests=1, failures=0, errors=0, skipped=0),
                dict(kind='failsafe-reports', name='TEST-p.PilotIT.xml', tests=1, failures=0, errors=0, skipped=0)]
            # The allowlist is synthetic for this positive publication fixture only.
            with patch('tools.draft_orbita.reviewed_it_run', return_value=True):
                full['stages'][-1]['test_reports'][1]['failures'] = 1
                prepared = draft.with_candidate(base, files, modes, engineering, full_run=full)
                self.assertEqual(prepared(claim, {}, Mock())['status'], 'validation_failed')
                publisher._request.assert_not_called()
                full['stages'][-1]['test_reports'][1]['failures'] = 0
                head = '2' * 40
                refs, prs = {}, []
                publisher.ref = lambda repo, branch: profile.revision if branch == 'main' else refs.get(branch)
                publisher.prepare = Mock(return_value=head)
                publisher.commit = Mock(return_value=dict(sha=head, tree=dict(sha=tree), parents=[dict(sha=profile.revision)]))
                publisher.drafts = lambda repo, branch: list(prs)
                class Interrupted(BaseException):
                    pass
                def create_ref(repo, branch, sha):
                    refs[branch] = sha
                    raise Interrupted()
                publisher.create_ref = Mock(side_effect=create_ref)
                def create_pr(repo, branch, base, number, body):
                    prs.append(dict(repo=repo, base_repo=repo, branch=branch, base=base, head=head,
                                    number=12, draft=True, state='open', body=body))
                publisher.create_draft = Mock(side_effect=create_pr)
                def resume():
                    return draft.with_candidate(base, files, modes, engineering, full_run=full)
                with self.assertRaises(Interrupted):
                    resume()(claim, {}, Mock())
                for _ in range(2):
                    restored = draft.with_candidate(base, files, modes, engineering)
                    self.assertEqual(restored(claim, {}, Mock())['status'], 'draft')
                publisher.create_ref.assert_called_once()
                publisher.create_draft.assert_called_once()
                self.assertEqual(restored.recovery_artifacts(claim)[0], {p: files[p] for p in PATHS})
                corrupted = json.loads(json.dumps(restored.prepared['evidence']))
                corrupted['runs']['full']['stages'][-1]['exit'] = False
                with closing(sqlite3.connect(draft.journal)) as db, db:
                    db.execute('UPDATE proof SET evidence=?', (json.dumps(corrupted),))
                self.assertEqual(resume()(claim, {}, Mock())['status'], 'invalid_evidence')
                with self.assertRaisesRegex(ValueError, 'evidence changed'):
                    resume().recovery_artifacts(claim)
