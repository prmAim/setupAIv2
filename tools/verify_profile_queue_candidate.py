"""Offline fixture probe of the same adapter assembly used by the disabled queue.

Only this probe substitutes synthetic source/Issue pins. Its report records both
the operator packet and fixture packet; it is not evidence about real Orbita code.
"""
import tempfile
from pathlib import Path

from tools.cycle_recovery import Recovery, fingerprint
from tools.orbita_operator_packet import validate
from tools.orbita_operator_queue import ScopeStop


def rehearse(root, packet):
    import pytest
    from test_orbita_queue_candidate import candidate_fixture

    validate(packet)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    journal = Recovery(root / 'rehearsal.sqlite')
    key = packet['tasks'][0]['run']
    digest = fingerprint(packet)
    if journal.progress(key + ':stop') is not None:
        raise ScopeStop('queue_rehearsal_binding_changed')
    if journal.initial_progress(key, dict(packet=digest)) != dict(packet=digest):
        journal.initial_progress(key + ':stop', dict(reason='queue_rehearsal_binding_changed'))
        raise ScopeStop('queue_rehearsal_binding_changed')
    with tempfile.TemporaryDirectory(prefix='candidate-fixture-') as temporary, pytest.MonkeyPatch.context() as pins:
        cycle, synthetic, _, runs, remote, expected = candidate_fixture(root, pins,
            grant_candidate=True, packet_input=packet, assembly=Path(temporary))
        result = cycle.run(key)
        if result.get('next_action') != 'candidate_prepared' or cycle.project.files() != expected:
            raise ScopeStop(result.get('stop_reason') or 'queue_candidate_unconfirmed')
        if remote.effects != ['claim'] or len(runs) not in (0, 3):
            raise ScopeStop('queue_fixture_effects_changed')
        report = dict(status='passed', stage='candidate_prepared', execution_packet=digest,
            fixture_packet=fingerprint(synthetic), fixture_base_tree=synthetic['initial_tree'],
            candidate=result['candidate'], claim=result['claim'], effects=remote.effects,
            synthetic_runner_calls=len(runs), live_calls=0, authorized=False)
        journal.progress(key + ':report', report)
        return report
