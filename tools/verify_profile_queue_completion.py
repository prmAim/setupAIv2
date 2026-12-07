"""Offline changed-#20 closeout probe; source, observations and effects are fixtures."""
import tempfile
from pathlib import Path

from tools.cycle_recovery import fingerprint
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_queue_rehearsal import bind_rehearsal


def rehearse(root, packet):
    import pytest
    from test_orbita_queue_candidate import candidate_fixture

    root, journal, run, digest = bind_rehearsal(root, packet)
    with tempfile.TemporaryDirectory(prefix='completion-fixture-') as temporary, pytest.MonkeyPatch.context() as pins:
        cycle, synthetic, _, runs, remote, _ = candidate_fixture(root, pins,
            grant_candidate=True, packet_input=packet, assembly=Path(temporary), complete=True)
        result = cycle.run(run)
        if result.get('next_action') != 'closeout_confirmed':
            raise ScopeStop(result.get('stop_reason') or 'queue_completion_unconfirmed')
        completion = result['completion']
        if not completion['closeout']['complete'] or remote.effects != ['claim', 'ref', 'pr', 'merge', 'comment', 'close']:
            raise ScopeStop('queue_fixture_effects_changed')
        report = dict(status='passed', stage='closeout_confirmed', execution_packet=digest,
            fixture_packet=fingerprint(synthetic), fixture_base_tree=synthetic['initial_tree'],
            completion=completion, effects=remote.effects, synthetic_runner_calls=len(runs),
            live_calls=0, authorized=False)
        journal.progress(run + ':report', report)
        return report
