"""Changed #20 through the shared controller; every external port is synthetic."""
import json
import pytest
from tools.orbita_queue_evidence import matrix
from test_orbita_queue_candidate import candidate_fixture


def completion_ports(remote, packet, goal):
    remote.issue.update(criteria=goal['criteria'], revision=goal['revision'], checked=[goal['criteria'][1]])
    remote.observations = None
    remote.review_rows = []
    remote.history = lambda binding: {}
    remote.result_reviews = []
    remote.result_review_approved = True

    def review_result(receipt):
        from tools.cycle_recovery import fingerprint
        remote.result_reviews.append(receipt)
        return dict(binding=fingerprint(receipt), approved=remote.result_review_approved, independent=True,
                    reviewer='synthetic-result-review', findings=[])

    def prepare(claim, profile, data, *, tested_tree):
        assert tested_tree == remote.candidate_snapshot()['tree']
        remote.head = remote.candidate_snapshot()['head']
        return remote.head

    def review(expected):
        row = remote.review(expected)
        row['checks'] = [dict(name=n, head=expected['head'], status='success') for n in ('targeted', 'full')]
        remote.review_rows.append(row)
        return row

    def evidence(binding):
        if remote.observations is not None:
            return remote.observations(binding)
        return {name: dict(binding=binding, status='passed', scope='synthetic',
            urls=['https://example.invalid/fixture/' + name]) for row in matrix(goal['issue_number']) for name in row['observations']}

    def ci(path):
        rows = [dict(id=i, workflow_id=int(w), path=p, repository=dict(full_name=packet['repository']),
            head_branch='main', head_sha=remote.merge_sha, event='push', run_attempt=1,
            status='completed', conclusion='success',
            html_url=f"https://github.com/{packet['repository']}/actions/runs/{i}")
            for i, (w, p) in enumerate(packet['main_ci'].items(), 501)]
        return dict(total_count=2, workflow_runs=rows) if '?' in path else next(r for r in rows if path.endswith('/' + str(r['id'])))

    remote.prepare = prepare
    remote.orbita_tree_payload = lambda data: dict(base_tree=remote.base_tree, tree=[
        dict(path=p, mode='100644', type='blob', content=s) for p, s in json.loads(data).items()])
    return dict(publisher=remote, review=review, merge_remote=remote, ci_request=ci,
        history=lambda binding: remote.history(binding), review_result=review_result,
        observations=evidence, issue_remote_for_claim=lambda *args: remote,
        permission=lambda phase, *_: phase in ('claim', 'engineering', 'publish', 'review', 'merge', 'closeout'))


def historical_a191(remote, binding):
    from hashlib import sha256
    files = remote.candidate_files()
    code = next(p for p in files if '/main/' in p and files[p] == b'class Fixture {}\n')
    test = next(p for p in files if '/test/' in p)
    return {'a191_buy_sell': dict(repository=binding['repository'], issue=20,
        criterion='20.2', observation='a191_buy_sell', tree='e' * 40,
        status='passed', scope='synthetic', urls=['https://example.invalid/history/a191'],
        coverage_complete=True, inputs={kind: {path: sha256(files[path]).hexdigest()}
            for kind, path in [('code', code), ('dependencies', 'backend/pom.xml'), ('tests', test)]})}


def current_without_a191(binding):
    return {name: dict(binding=binding, status='passed', scope='synthetic',
        urls=['https://example.invalid/current/' + name]) for row in matrix(20)
        for name in row['observations'] if name != 'a191_buy_sell'}


def test_historical_a191_completes_only_with_applicability_and_result_review(tmp_path, monkeypatch):
    cycle, packet, _, _, remote, _ = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True, complete=True)
    remote.observations = current_without_a191
    remote.history = lambda binding: historical_a191(remote, binding)
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['next_action'] == 'closeout_confirmed', result
    assert remote.result_reviews[-1]['evidence'][matrix(20)[1]['criterion']]['history']['a191_buy_sell']['applicability'] == 'applicable'
    assert 'Historical acceptance' in remote.comments[-1]['body']
    assert 'a191_buy_sell: applicable' in remote.comments[-1]['body']
    assert remote.issue['checked'] == [matrix(20)[1]['criterion']]


def test_changed20_completes_with_each_criterion_and_exact_main_ci(tmp_path, monkeypatch):
    cycle, packet, _, runs, remote, _ = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True, complete=True)
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['next_action'] == 'closeout_confirmed', result
    completion = result['completion']
    assert completion['closeout']['complete'] is True
    assert completion['closeout']['readback']['state'] == 'closed'
    assert completion['closeout']['readback']['state_reason'] == 'completed'
    assert len(completion['main_ci']['runs']) == 2
    assert all(r['head_sha'] == remote.merge_sha and r['event'] == 'push' for r in completion['main_ci']['runs'])
    assert remote.effects == ['claim', 'ref', 'pr', 'merge', 'comment', 'close']
    assert all(r['review_head'] == result['expected']['head'] for r in remote.review_rows)
    repeated = cycle.run(packet['tasks'][0]['run'])
    assert repeated['next_action'] == 'closeout_confirmed', repeated
    assert remote.effects == ['claim', 'ref', 'pr', 'merge', 'comment', 'close']
    assert len(runs) == 3


def test_green_with_missing_observation_keeps_partial_report_and_stops(tmp_path, monkeypatch):
    cycle, packet, _, _, remote, _ = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True, complete=True)
    remote.observations = lambda binding: dict(status='GREEN', model_approved=True)
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['next_action'] == 'stop', result
    assert result['stop_reason'] == 'queue_criteria_incomplete'
    assert remote.issue['state'] == 'open'
    assert remote.issue['checked'] == [matrix(20)[1]['criterion']]
    assert remote.effects == ['claim', 'ref', 'pr', 'merge', 'comment']
    assert 'resource_windows' in remote.comments[-1]['body']
    assert 'реальный тариф' in remote.comments[-1]['body']
    assert cycle.run(packet['tasks'][0]['run'])['next_action'] == 'stop'
    assert remote.effects.count('comment') == 1


def test_foreign_evidence_stays_stopped_after_original_inputs_restored(tmp_path, monkeypatch):
    cycle, packet, _, _, remote, _ = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True, complete=True)
    remote.observations = lambda binding: {'resource_windows': dict(binding=binding | dict(issue=21))}
    run = packet['tasks'][0]['run']
    assert cycle.run(run)['stop_reason'] == 'queue_evidence_binding_changed'
    remote.observations = None
    assert cycle.run(run)['stop_reason'] == 'queue_evidence_binding_changed'
    assert remote.effects == ['claim', 'ref', 'pr', 'merge']


@pytest.mark.parametrize('scenario,expected', [
    ('current', 'closeout_confirmed'), ('historical', 'closeout_confirmed'),
    ('code-changed', 'stop'), ('dependencies-changed', 'stop'), ('tests-changed', 'stop'),
    ('unknown', 'stop'), ('permission-missing', 'stop'), ('refreshed', 'closeout_confirmed'),
    ('review-refused', 'stop'), ('no-changes', 'closeout_confirmed')])
def test_completion_rehearsal_restarts_without_repeating_external_writes(tmp_path, scenario, expected):
    import os
    import subprocess
    import sys
    from tools import orbita_operator_packet as packets
    from tools.cycle_recovery import fingerprint
    from tools.verify_orbita_postgres import IMAGES
    packet = packets.packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                                dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    path = tmp_path / 'packet.json'
    path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    reports = []
    for _ in range(2):
        process = subprocess.run([sys.executable, '-B', '-m', 'tools.orbita_operator', 'queue-packet',
            'rehearse-completion', '--packet', str(path), '--root', str(tmp_path / 'state'), '--scenario', scenario],
            capture_output=True, text=True, timeout=180,
            env=os.environ | dict(SETUPAIV2_QUEUE_OPERATOR_COMMIT=packet['operator_commit'],
                                  SETUPAIV2_QUEUE_RUNTIME_IMAGE=packet['runtime_image']))
        assert process.returncode == 0, process.stderr[-3000:] + process.stdout[-2000:]
        reports.append(json.loads(process.stdout))
    # Re-entry observes a saved stop during admission, not its original stage.
    assert reports[0]['completion'] == reports[1]['completion']
    assert reports[0]['evidence'] == reports[1]['evidence']
    assert reports[0]['result_review'] == reports[1]['result_review']
    assert reports[0]['result'].get('stop_reason') == reports[1]['result'].get('stop_reason')
    assert reports[0]['stage'] == expected
    assert [r['synthetic_runner_calls'] for r in reports] == ([0, 0] if scenario == 'no-changes' else [3, 0])
    assert reports[0]['effects'] == reports[1]['effects']
    assert ('close' in reports[1]['effects']) == (expected == 'closeout_confirmed')
    if expected == 'stop':
        assert reports[0]['result']['stop_reason'] == (
            'queue_result_review_unconfirmed' if scenario == 'review-refused' else 'queue_criteria_incomplete')
    if scenario not in ('current', 'review-refused', 'no-changes'):
        assert reports[0]['evidence']['evidence'][matrix(20)[1]['criterion']]['accepted'] == matrix(20)[1]['accepted']
    assert reports[0]['live_calls'] == reports[1]['live_calls'] == 0
    if scenario == 'no-changes':
        assert reports[0]['effects'] == ['claim', 'comment', 'close']
        assert reports[0]['completion']['verified_main'] == packet['initial_revision']
        assert 'merge_commit' not in reports[0]['completion']


@pytest.mark.parametrize('failure', ['review_head', 'ci_sha', 'criteria', 'unknown_comment'])
def test_completion_guards_prevent_close_and_preserve_unknown_effect(tmp_path, monkeypatch, failure):
    from dataclasses import replace
    cycle, packet, _, _, remote, _ = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True, complete=True)
    if failure == 'review_head':
        review = cycle.project.review
        cycle.project = replace(cycle.project, review=lambda expected: review(expected) | dict(review_head='f' * 40))
    elif failure == 'ci_sha':
        request = cycle.project.ci.request
        def wrong_sha(path):
            result = request(path)
            if 'workflow_runs' in result:
                result['workflow_runs'][0]['head_sha'] = 'f' * 40
            return result
        cycle.project.ci.request = wrong_sha
    elif failure == 'criteria':
        remote.issue['criteria'] = ['changed criterion']
    else:
        def unknown(*args):
            remote.effects.append('unknown_comment')
            raise TimeoutError()
        remote.apply = unknown
    run = packet['tasks'][0]['run']
    result = cycle.run(run)
    expected_reason = dict(review_head='review_not_ready', ci_sha='ci_binding_changed',
                           criteria='criteria_changed', unknown_comment='closeout_unconfirmed')[failure]
    assert result['stop_reason'] == expected_reason, result
    assert remote.issue['state'] == 'open'
    assert 'close' not in remote.effects and 'dispatch' not in remote.effects
    effects = list(remote.effects)
    assert cycle.run(run)['stop_reason'] == expected_reason
    assert remote.effects == effects
