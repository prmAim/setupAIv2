"""Already satisfied #20, with synthetic current evidence and no publication."""
from tools.cycle_recovery import completion_ready
from test_orbita_queue_candidate import candidate_fixture
import pytest


def test_unchanged20_uses_existing_ci_and_reviews_without_engineering_or_pr(tmp_path, monkeypatch):
    cycle, packet, _, runs, remote, _ = candidate_fixture(tmp_path, monkeypatch, complete=True, no_changes=True)
    run = packet['tasks'][0]['run']
    first = cycle.run(run)
    assert first['next_action'] == 'closeout_confirmed', first
    completion = first['completion']
    assert completion_ready(completion)
    assert completion['verified_main'] == packet['initial_revision']
    assert completion['outcome'] == 'no_changes'
    assert 'merge_commit' not in completion and 'publication' not in first
    assert completion['closeout']['readback']['state_reason'] == 'completed'
    assert remote.effects == ['claim', 'comment', 'close']
    assert len(remote.result_reviews) == 1
    assert runs == []
    assert cycle.run(run) == first
    assert len(remote.result_reviews) == 1 and remote.effects == ['claim', 'comment', 'close']


@pytest.mark.parametrize('failure,reason', [
    ('missing', 'queue_criteria_incomplete'),
    ('review', 'queue_result_review_unconfirmed'),
    ('ci-sha', 'ci_binding_changed'),
    ('ci-missing', 'ci_missing'),
    ('ci-coverage', 'ci_missing'),
    ('ci-failed', 'ci_not_successful'),
    ('readback', 'closeout_readback_changed'),
    ('unknown-comment', 'closeout_unconfirmed'),
    ('main-moved', 'main_verification_failed'),
])
def test_no_changes_refusals_never_publish_or_close(tmp_path, monkeypatch, failure, reason):
    cycle, packet, _, runs, remote, _ = candidate_fixture(tmp_path, monkeypatch, complete=True, no_changes=True)
    if failure == 'missing':
        remote.observations = lambda binding: {}
    elif failure == 'review':
        remote.result_review_approved = False
    elif failure == 'ci-sha':
        remote.merge_sha = 'f' * 40
    elif failure in ('ci-missing', 'ci-coverage', 'ci-failed'):
        original = cycle.project.ci.request
        def ci(path):
            data = original(path)
            if failure == 'ci-missing' and '?' in path:
                return dict(total_count=0, workflow_runs=[])
            if failure == 'ci-coverage':
                return dict(total_count=1, workflow_runs=data['workflow_runs'][:1]) if '?' in path else data
            rows = data['workflow_runs'] if '?' in path else [data]
            for row in rows:
                row['conclusion'] = 'failure'
            return data
        cycle.project.ci.request = ci
    elif failure == 'readback':
        original = remote.apply
        def apply(*args):
            original(*args)
            if args[0] == 'close':
                remote.issue['state_reason'] = 'not_planned'
        remote.apply = apply
    elif failure == 'unknown-comment':
        def apply(*args):
            remote.effects.append('unknown-comment')
            raise TimeoutError()
        remote.apply = apply
    elif failure == 'main-moved':
        original = cycle.github
        def github(args):
            result = original(args)
            # Allow the initial claim, then advance the external branch.
            if args[-1].endswith('/git/ref/heads/main') and remote.effects:
                result['object']['sha'] = 'f' * 40
            return result
        cycle.github = github
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['next_action'] == 'stop' and result['stop_reason'] == reason, result
    expected_effects = {'missing': ['claim', 'comment'], 'readback': ['claim', 'comment', 'close'],
                        'unknown-comment': ['claim', 'unknown-comment']}.get(failure, ['claim'])
    assert remote.effects == expected_effects
    assert not result.get('completion') or not completion_ready(result['completion'])
    assert runs == []
    assert cycle.run(packet['tasks'][0]['run'])['stop_reason'] == reason
    assert remote.effects == expected_effects


def test_recovery_rechecks_main_after_confirmed_completion(tmp_path, monkeypatch):
    cycle, packet, _, _, remote, _ = candidate_fixture(tmp_path, monkeypatch, complete=True, no_changes=True)
    run = packet['tasks'][0]['run']
    assert cycle.run(run)['next_action'] == 'closeout_confirmed'
    original = cycle.github
    def github(args):
        result = original(args)
        if args[-1].endswith('/git/ref/heads/main'):
            result['object']['sha'] = 'f' * 40
        return result
    cycle.github = github
    result = cycle.run(run)
    assert result['stop_reason'] == 'main_verification_failed'
    assert not completion_ready(result['completion'])
    assert remote.effects == ['claim', 'comment', 'close']
