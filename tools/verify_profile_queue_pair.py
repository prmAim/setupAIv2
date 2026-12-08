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
CRASHES = ('none', 'handoff', 'claim', 'pr', 'comment', 'close', 'dispatch', 'closeout', 'claim-intent', 'second-pr')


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


def rehearse(root, packet, scenario='merge-merge', *, crash='none'):
    import pytest
    from test_orbita_queue_pair import pair_fixture
    if scenario not in SCENARIOS:
        raise ScopeStop('queue_rehearsal_scenario_invalid')
    root, journal, run, digest = bind_rehearsal(root, packet)
    if journal.initial_progress(run + ':scenario', scenario) != scenario:
        raise ScopeStop('queue_rehearsal_scenario_changed')
    stopped = journal.progress(run + ':pair-stop')
    if stopped:
        raise ScopeStop(stopped['reason'])
    if journal.progress(run + ':started'):
        if any(not (root / path).is_file() for path in
               ('queue/controller.sqlite', 'issue-20.sqlite', 'issue-21.sqlite')):
            journal.initial_progress(run + ':pair-stop', dict(reason='queue_recovery_state_missing'))
            raise ScopeStop('queue_recovery_state_missing')
        from tools.cycle_recovery import Recovery
        from tools.orbita_queue_recovery import verify_saved_bindings
        try:
            verify_saved_bindings(Recovery(root / 'queue/controller.sqlite'), packet)
        except ScopeStop as error:
            journal.initial_progress(run + ':pair-stop', dict(reason=str(error)))
            raise
    from tools.verify_profile_cycle import persistent_remote, read_fixture_journal
    def remote_factory(fixture, **configuration):
        interrupted_issue = 21 if crash.startswith('second-') else 20
        remote = persistent_remote(fixture, root / ('issue-' + str(configuration['number']) + '.sqlite'),
            crash.removeprefix('second-') if configuration['number'] == interrupted_issue else 'none', **configuration)
        if crash == 'claim-intent' and configuration['number'] == 20:
            import os
            remote.post = lambda *args: os._exit(81)
        return remote
    with tempfile.TemporaryDirectory(prefix='pair-fixture-') as temporary, pytest.MonkeyPatch.context() as pins:
        if crash == 'closeout':
            import os
            from tools.cycle_recovery import Recovery
            class InterruptedRecovery(Recovery):
                def progress(self, key, update=None):
                    result = super().progress(key, update)
                    if key == run and update is not None and update.get('next_action') == 'closeout_confirmed':
                        os._exit(81)
                    return result
            pins.setattr('tools.orbita_operator_adapters.Recovery', InterruptedRecovery)
        unchanged = scenario.startswith('second-')
        cycle, synthetic, first, second, build = pair_fixture(Path(temporary), pins,
            first_unchanged=unchanged or scenario.startswith('unchanged-'),
            second_unchanged=unchanged or scenario.endswith('-unchanged'), packet_input=packet, state_root=root,
            remote_factory=remote_factory)
        journal.initial_progress(run + ':started', dict(packet=fingerprint(synthetic)))
        def configure(*args):
            if crash == 'handoff':
                import os
                os._exit(81)
            following = build(*args)
            if scenario == 'second-missing':
                second.observations = lambda binding: {}
            elif scenario.startswith('second-history'):
                second_history(second, changed=scenario.endswith('-changed'))
            return following
        result = execute_pair(cycle, configure)
        expected = 'stopped' if scenario in ('second-missing', 'second-history-changed') else 'completed'
        if result['status'] != expected or expected == 'stopped' and result['reason'] != 'queue_criteria_incomplete':
            journal.initial_progress(run + ':pair-stop', dict(reason=result['reason'] or 'queue_pair_unconfirmed'))
            raise ScopeStop(result['reason'] or 'queue_pair_unconfirmed')
        counts = {str(n): dict(Counter(remote.effects)) for n, remote in ((20, first), (21, second))}
        requests = {str(n): read_fixture_journal(root / f'issue-{n}.sqlite')[1] for n in (20, 21)}
        if (counts['20'].get('claim') != 1 or counts['21'].get('claim') != 1
                or counts['20'].get('dispatch') != 1 or counts['21'].get('dispatch', 0) != 0
                or requests != counts
                or any(count != 1 for effects in counts.values() for count in effects.values())):
            raise ScopeStop('queue_fixture_effects_changed')
        report = dict(status='passed', scenario=scenario, execution_packet=digest,
            fixture_packet=fingerprint(synthetic), result=result, counts=counts, requests=requests,
            evidence=[cycle.recovery.progress('queue-evidence:' + task['run']) for task in synthetic['tasks']],
            result_reviews=[cycle.recovery.progress('queue-result-review:' + task['run']) for task in synthetic['tasks']],
            live_calls=0, authorized=False)
        return journal.progress(run + ':report', report)
