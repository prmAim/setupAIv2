"""Synthetic pair through the admitted adapters, with separate task evidence."""
from test_orbita_queue_candidate import candidate_fixture
from dataclasses import replace
from tools.orbita_operator_adapters import assemble_queue_completion
from tools.orbita_queue_evidence import matrix
from tools.cycle_recovery import completion_sha
from test_orbita_queue_completion import completion_ports
from test_profile_cycle import Remote
from tools.verify_profile_queue import QueueRemote
import pytest


class PairRemote(QueueRemote):
    def __init__(self, remotes, packet):
        super().__init__(remotes)
        self.packet = packet
        self.baseline = None

    def github(self, args):
        route = args[-1]
        if route == 'repos/' + self.packet['repository']:
            return dict(id=self.packet['repository_id'], full_name=self.packet['repository'])
        if route.endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=self.current_main()))
        if '/git/commits/' in route:
            from tools.project_gate import tree_id
            merged = [r for r in self.remotes.values() if r.merged]
            files = merged[-1].candidate_files() if merged else self.baseline
            return dict(sha=self.current_main(), tree=dict(sha=tree_id(files, dict.fromkeys(files, '100644'))))
        return super().github(args)


def pair_fixture(root, monkeypatch, *, first_unchanged, second_unchanged, packet_input=None, state_root=None,
                 second_grant=True, source_files=None, remote_factory=None):
    cycle, packet, _, first_runs, first, _ = candidate_fixture(root, monkeypatch,
        complete=True, no_changes=first_unchanged, handoff=True, grant_candidate=True,
        packet_input=packet_input, state_root=state_root, source_files=source_files, remote_factory=remote_factory)
    second = (remote_factory or Remote)(first.fixture, number=21, merge_sha='d' * 40)
    queue = PairRemote({20: first, 21: second}, packet)
    queue.baseline = cycle.project.baseline
    cycle.github = queue.github
    first.ref = lambda repo, branch: queue.current_main() if branch == 'main' else first.refs.get(branch)
    def build(task, revision, files, modes):
        assembly = root / 'second'
        assembly.mkdir()
        following, _, _, runs, _, _ = candidate_fixture(root, monkeypatch,
            assembly=assembly, complete=True, no_changes=second_unchanged, grant_candidate=second_grant,
            packet_input=packet, continuation=(21, revision, files, modes, second, queue), state_root=state_root)
        second.ref = lambda repo, branch: queue.current_main() if branch == 'main' else second.refs.get(branch)
        return following
    return cycle, packet, first, second, build


def unchanged_pair(root, monkeypatch):
    cycle, packet, _, _, first, _ = candidate_fixture(root, monkeypatch,
        complete=True, no_changes=True, handoff=True)
    second = Remote(first.fixture, number=21)
    queue = QueueRemote({20: first, 21: second})
    original = cycle.github
    def github(args):
        if '/issues' in args[-1] or args[0] == 'graphql':
            return queue.github(args)
        return original(args)
    cycle.github = github
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['next_action'] == 'dispatched', result
    sha = completion_sha(result['completion'])
    goal = cycle.project.target | dict(issue_number=21, revision=sha,
        criteria=[row['criterion'] for row in matrix(21)])
    ports = completion_ports(second, packet, goal)
    second.merge_sha = sha
    second.issue['main_sha'] = sha
    next_cycle = assemble_queue_completion(packet, state=root / 'queue',
        baseline=cycle.project.files(), modes=cycle.project.file_modes, goal=goal, issue_body='',
        role=cycle.project.role, github=github, post=queue.post, runner=lambda *a, **k: None,
        parent_date='2026-12-07T00:00:00Z', no_changes=True, **ports)
    second.candidate_snapshot = next_cycle.project.snapshot
    second.base_tree = next_cycle.project.draft.profile.project_tree
    second.candidate_files = next_cycle.project.files
    return next_cycle, packet, first, second, result['completion']['task']


def test_unchanged_first_dispatches_confirmed_second_once(tmp_path, monkeypatch):
    cycle, packet, _, _, remote, _ = candidate_fixture(tmp_path, monkeypatch,
        complete=True, no_changes=True, handoff=True)
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['next_action'] == 'dispatched', result
    assert result['completion']['task']['run_id'] == packet['tasks'][1]['run']
    assert remote.effects == ['claim', 'comment', 'close', 'dispatch']


def test_second_completes_with_own_evidence_at_confirmed_main(tmp_path, monkeypatch):
    cycle, packet, first, second, task = unchanged_pair(tmp_path, monkeypatch)
    result = cycle.run(task['run_id'], task=task)
    assert result['next_action'] == 'closeout_confirmed', result
    assert second.effects == ['claim', 'comment', 'close']
    assert first.effects == ['claim', 'comment', 'close', 'dispatch']
    assert result['claim_profile']['profile']['issue'] == 21
    assert set(result['completion']['closeout']['prepared']['checked']) == {
        row['criterion'] for row in matrix(21)}


@pytest.mark.parametrize('first_unchanged,second_unchanged', [(False, False), (False, True), (True, False), (True, True)])
def test_pair_runs_both_outcomes_without_manual_handoff(tmp_path, monkeypatch, first_unchanged, second_unchanged):
    from tools.orbita_operator_adapters import execute_pair
    cycle, packet, first, second, build = pair_fixture(tmp_path, monkeypatch,
        first_unchanged=first_unchanged, second_unchanged=second_unchanged)
    report = execute_pair(cycle, build)
    assert report['status'] == 'completed', (report['reason'], [
        (r.get('failure_stage'), r.get('stop_reason'), r.get('completion'), r.get('engineering'))
        for r in report['results']])
    assert report['results'][1]['claim_profile']['revision'] == (
        packet['initial_revision'] if first_unchanged else first.merge_sha)
    assert first.effects.count('claim') == second.effects.count('claim') == 1
    assert first.effects.count('dispatch') == 1 and 'dispatch' not in second.effects
    assert second.issue['state'] == 'closed'


@pytest.mark.parametrize('failure,reason', [
    ('missing', 'queue_criteria_incomplete'), ('foreign', 'queue_evidence_binding_changed'),
    ('review', 'queue_result_review_unconfirmed'), ('main-moved', 'orbita_identity_changed'),
    ('old-base', 'queue_second_adapter_changed'),
])
def test_second_failure_preserves_first_and_stops_pair(tmp_path, monkeypatch, failure, reason):
    from tools.orbita_operator_adapters import execute_pair
    cycle, packet, first, second, build = pair_fixture(tmp_path, monkeypatch,
        first_unchanged=True, second_unchanged=True)
    def configure(*args):
        following = build(*args)
        if failure == 'missing':
            second.observations = lambda binding: {}
        elif failure == 'foreign':
            second.observations = lambda binding: {matrix(21)[0]['observations'][0]:
                dict(binding=binding | dict(issue=20))}
        elif failure == 'review':
            second.result_review_approved = False
        elif failure == 'old-base':
            following.revision = 'f' * 40
        else:
            original = following.github
            def github(args):
                row = original(args)
                if args[-1].endswith('/git/ref/heads/main'):
                    row['object']['sha'] = 'f' * 40
                return row
            following.github = github
        return following
    report = execute_pair(cycle, configure)
    assert (report['status'], report['reason']) == ('stopped', reason), report
    assert first.issue['state'] == 'closed' and second.issue['state'] == 'open'
    assert first.effects == ['claim', 'comment', 'close', 'dispatch']
    assert 'close' not in second.effects
    if failure in ('main-moved', 'old-base'):
        assert second.effects == []


@pytest.mark.parametrize('scenario,expected', [('unchanged-unchanged', 'completed'),
    ('second-history', 'completed'), ('second-history-changed', 'stopped')])
def test_pair_rehearsal_cli_reports_both_confirmed_results(tmp_path, scenario, expected):
    import json
    import os
    import subprocess
    import sys
    from tools.orbita_operator_packet import packet_for
    from tools.cycle_recovery import fingerprint
    from tools.verify_orbita_postgres import IMAGES
    packet = packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                        dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    path = tmp_path / 'packet.json'
    path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    process = subprocess.run([sys.executable, '-B', '-m', 'tools.orbita_operator', 'queue-packet',
        'rehearse-pair', '--packet', str(path), '--root', str(tmp_path / 'state'),
        '--scenario', scenario], capture_output=True, text=True, timeout=180,
        env=os.environ | dict(SETUPAIV2_QUEUE_OPERATOR_COMMIT=packet['operator_commit'],
                              SETUPAIV2_QUEUE_RUNTIME_IMAGE=packet['runtime_image']))
    assert process.returncode == 0, process.stderr[-3000:] + process.stdout[-2000:]
    report = json.loads(process.stdout)
    assert report['result']['status'] == expected
    assert report['counts'] == {'20': {'claim': 1, 'comment': 1, 'close': 1, 'dispatch': 1},
                                '21': {'claim': 1, 'comment': 1} | ({'close': 1} if expected == 'completed' else {})}
    assert report['live_calls'] == 0 and report['authorized'] is False
    assert len(report['evidence']) == len(report['result']['results']) == 2
    if scenario.startswith('second-history'):
        proof = report['evidence'][1]['evidence'][matrix(21)[0]['criterion']]
        assert proof['accepted'] == matrix(21)[0]['accepted']
        history = proof['history']['intent_reserve_before_send']
        assert history['applicability'] == ('applicable' if expected == 'completed' else 'changed')


@pytest.mark.parametrize('failure', ['partial', 'readback', 'blocker'])
def test_first_unconfirmed_or_second_blocked_never_claims_second(tmp_path, monkeypatch, failure):
    from tools.orbita_operator_adapters import execute_pair
    cycle, packet, first, second, build = pair_fixture(tmp_path, monkeypatch,
        first_unchanged=True, second_unchanged=True)
    if failure == 'partial':
        first.observations = lambda binding: {}
    elif failure == 'readback':
        original = first.apply
        def apply(*args):
            original(*args)
            if args[0] == 'close':
                first.issue['state_reason'] = 'not_planned'
        first.apply = apply
    else:
        original = cycle.github
        def github(args):
            row = original(args)
            if args[-1].endswith('/issues/21'):
                row['issue_dependencies_summary'] = dict(total_blocked_by=1, blocked_by=1)
            if '/issues/21/dependencies/blocked_by?' in args[-1]:
                return [[dict(number=19, state='open')]]
            return row
        cycle.github = github
    report = execute_pair(cycle, build)
    assert report['status'] == 'stopped', report
    assert second.effects == [] and 'dispatch' not in first.effects


def test_first_it_admission_cannot_authorize_second(tmp_path, monkeypatch):
    from tools.orbita_operator_adapters import execute_pair
    cycle, packet, first, second, build = pair_fixture(tmp_path, monkeypatch,
        first_unchanged=True, second_unchanged=False, second_grant=None)
    report = execute_pair(cycle, build)
    assert (report['status'], report['reason']) == ('stopped', 'queue_it_permission_missing'), report
    assert second.effects == ['claim']


def test_second_profile_missing_file_stops_before_claim(tmp_path, monkeypatch):
    from tools.orbita_operator_adapters import execute_pair
    from tools.orbita_operator_queue import profiles
    scopes = profiles()
    files = {p: b'class Fixture {}\n' for scope in scopes for p in scope['writable_files']}
    files['backend/pom.xml'] = b'<project>fixture dependencies</project>\n'
    absent = next(p for p in scopes[1]['writable_files'] if p not in scopes[0]['writable_files'])
    files.pop(absent)
    cycle, packet, first, second, build = pair_fixture(tmp_path, monkeypatch,
        first_unchanged=True, second_unchanged=True, second_grant=None, source_files=files)
    report = execute_pair(cycle, build)
    assert report['status'] == 'stopped'
    assert second.effects == [], report
