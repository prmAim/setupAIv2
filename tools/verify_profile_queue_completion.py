"""Offline #20 closeout probe; source, observations and effects are fixtures."""
import tempfile
from pathlib import Path

from tools.cycle_recovery import fingerprint
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_queue_rehearsal import bind_rehearsal

SCENARIOS = ('current', 'historical', 'code-changed', 'dependencies-changed', 'tests-changed',
             'unknown', 'permission-missing', 'refreshed', 'review-refused', 'no-changes')


def configure_history(remote, scenario):
    """Synthetic external evidence only; never qualifies real Orbita history."""
    from test_orbita_queue_completion import historical_a191, current_without_a191

    def history(binding):
        result = historical_a191(remote, binding)
        proof = result['a191_buy_sell']
        if scenario in ('unknown', 'permission-missing'):
            proof['coverage_complete'] = False
        if scenario.endswith('-changed') or scenario == 'refreshed':
            group = scenario.removesuffix('-changed') if scenario != 'refreshed' else 'code'
            path = next(iter(proof['inputs'][group]))
            proof['inputs'][group][path] = '0' * 64
        return result

    if scenario != 'current':
        remote.history = history
        if scenario != 'refreshed':
            remote.observations = current_without_a191
        if scenario == 'permission-missing':
            def denied(binding):
                return current_without_a191(binding) | {'a191_buy_sell': dict(binding=binding,
                    status='not_run', reason='permission_missing', scope='synthetic', urls=[])}
            remote.observations = denied
        if scenario == 'review-refused':
            remote.result_review_approved = False


def rehearse(root, packet, scenario='current'):
    import pytest
    from test_orbita_queue_candidate import candidate_fixture

    if scenario not in SCENARIOS:
        raise ScopeStop('queue_rehearsal_scenario_invalid')
    root, journal, run, digest = bind_rehearsal(root, packet)
    if journal.initial_progress(run + ':scenario', scenario) != scenario:
        raise ScopeStop('queue_rehearsal_scenario_changed')
    with tempfile.TemporaryDirectory(prefix='completion-fixture-') as temporary, pytest.MonkeyPatch.context() as pins:
        cycle, synthetic, _, runs, remote, _ = candidate_fixture(root, pins,
            grant_candidate=True, packet_input=packet, assembly=Path(temporary), complete=True,
            no_changes=scenario == 'no-changes')
        if scenario != 'no-changes':
            configure_history(remote, scenario)
        result = cycle.run(run)
        stopped = scenario in ('code-changed', 'dependencies-changed', 'tests-changed',
                               'unknown', 'permission-missing', 'review-refused')
        expected_stage = 'stop' if stopped else 'closeout_confirmed'
        expected_reason = ('queue_result_review_unconfirmed' if scenario == 'review-refused'
                           else 'queue_criteria_incomplete') if stopped else None
        if result.get('next_action') != expected_stage or result.get('stop_reason') != expected_reason:
            raise ScopeStop(result.get('stop_reason') or 'queue_completion_unconfirmed')
        completion = result.get('completion')
        effects = ['claim'] if scenario == 'no-changes' else ['claim', 'ref', 'pr', 'merge']
        if scenario != 'review-refused':
            effects.append('comment')
        if not stopped:
            effects.append('close')
        if (remote.effects != effects or (not stopped and not completion['closeout']['complete'])
                or stopped and remote.issue['state'] != 'open'):
            raise ScopeStop('queue_fixture_effects_changed')
        report = dict(status='passed', stage=expected_stage, scenario=scenario, execution_packet=digest,
            fixture_packet=fingerprint(synthetic), fixture_base_tree=synthetic['initial_tree'],
            result=result, completion=completion, evidence=cycle.recovery.progress('queue-evidence:' + run),
            result_review=cycle.recovery.progress('queue-result-review:' + run),
            effects=remote.effects, synthetic_runner_calls=len(runs),
            live_calls=0, authorized=False)
        journal.progress(run + ':report', report)
        return report
