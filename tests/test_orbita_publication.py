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
        from unittest.mock import Mock
        from tools.draft import Draft
        from tools.draft_orbita import OrbitaProfile, PATHS, REGRESSION
        from tools.orbita_runner import COMMANDS
        base = dict.fromkeys(PATHS, b'old')
        files = dict.fromkeys(PATHS, b'new')
        modes = dict.fromkeys(PATHS, '100644')
        tree = tree_id(files, modes)
        profile = OrbitaProfile('a' * 40, tree_id(base, modes))
        def evidence(commands):
            return dict(status='passed', tree=tree, image=profile.image, container='f' * 64,
                        tracked_inputs_unchanged=True, network='none',
                        stages=[dict(directory=d, command=list(argv), exit=0) for d, argv in commands])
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
