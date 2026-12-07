"""Sealed pair rehearsal with synthetic external effects; no live capabilities."""
from collections import Counter
import tempfile
from pathlib import Path

from tools.cycle_recovery import fingerprint
from tools.orbita_operator_adapters import execute_pair
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_queue_rehearsal import bind_rehearsal


SCENARIOS = ('merge-merge', 'merge-unchanged', 'unchanged-merge', 'unchanged-unchanged',
             'second-missing', 'second-history', 'second-history-changed')


def second_history(remote, changed=False):
    from hashlib import sha256
    from tools.orbita_queue_evidence import matrix
    row = matrix(21)[0]
    name = row['observations'][0]

    def history(binding):
        files = remote.candidate_files()
        paths = dict(code=next(p for p in files if '/main/' in p), dependencies='backend/pom.xml',
                     tests=next(p for p in files if '/test/' in p))
        inputs = {kind: {path: sha256(files[path]).hexdigest()} for kind, path in paths.items()}
        if changed:
            inputs['code'][paths['code']] = '0' * 64
        return {name: dict(repository=binding['repository'], issue=21, criterion=row['id'],
            observation=name, tree='e' * 40, status='passed', scope='synthetic',
            urls=['https://example.invalid/history/journal'], coverage_complete=True, inputs=inputs)}

    remote.history = history
    remote.observations = lambda binding: {
        item: dict(binding=binding, status='passed', scope='synthetic',
                   urls=['https://example.invalid/current/' + item])
        for criterion in matrix(21) for item in criterion['observations'] if item != name}


def rehearse(root, packet, scenario='merge-merge'):
    import pytest
    from test_orbita_queue_pair import pair_fixture
    if scenario not in SCENARIOS:
        raise ScopeStop('queue_rehearsal_scenario_invalid')
    root, journal, run, digest = bind_rehearsal(root, packet)
    if journal.initial_progress(run + ':scenario', scenario) != scenario:
        raise ScopeStop('queue_rehearsal_scenario_changed')
    recorded = journal.progress(run + ':report')
    if recorded is not None:
        return recorded
    # Unknown interrupted pair needs the separate recovery work (#115).
    if not journal.reserve_effect(run + ':pair', fingerprint([packet, scenario])):
        raise ScopeStop('queue_pair_recovery_required')
    with tempfile.TemporaryDirectory(prefix='pair-fixture-') as temporary, pytest.MonkeyPatch.context() as pins:
        unchanged = scenario.startswith('second-')
        cycle, synthetic, first, second, build = pair_fixture(Path(temporary), pins,
            first_unchanged=unchanged or scenario.startswith('unchanged-'),
            second_unchanged=unchanged or scenario.endswith('-unchanged'), packet_input=packet, state_root=root)
        def configure(*args):
            following = build(*args)
            if scenario == 'second-missing':
                second.observations = lambda binding: {}
            elif scenario.startswith('second-history'):
                second_history(second, changed=scenario.endswith('-changed'))
            return following
        result = execute_pair(cycle, configure)
        expected = 'stopped' if scenario in ('second-missing', 'second-history-changed') else 'completed'
        if result['status'] != expected or expected == 'stopped' and result['reason'] != 'queue_criteria_incomplete':
            raise ScopeStop(result['reason'] or 'queue_pair_unconfirmed')
        counts = {str(n): dict(Counter(remote.effects)) for n, remote in ((20, first), (21, second))}
        if (counts['20'].get('claim') != 1 or counts['21'].get('claim') != 1
                or counts['20'].get('dispatch') != 1 or counts['21'].get('dispatch', 0) != 0
                or any(count != 1 for effects in counts.values() for count in effects.values())):
            raise ScopeStop('queue_fixture_effects_changed')
        report = dict(status='passed', scenario=scenario, execution_packet=digest,
            fixture_packet=fingerprint(synthetic), result=result, counts=counts,
            evidence=[cycle.recovery.progress('queue-evidence:' + task['run']) for task in synthetic['tasks']],
            result_reviews=[cycle.recovery.progress('queue-result-review:' + task['run']) for task in synthetic['tasks']],
            live_calls=0, authorized=False)
        return journal.progress(run + ':report', report)
