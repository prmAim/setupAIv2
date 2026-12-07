"""Acceptance runs the same public profile interface in fresh processes."""
import subprocess
import sys
import json
import os
from pathlib import Path
import pytest
from tools import verify_profile_queue
from tools.cycle_recovery import fingerprint


def scope_packet():
    return json.loads(Path(verify_profile_queue.__file__).with_name('verify_profile_queue_scopes.json').read_text())


@pytest.mark.parametrize('field,value', [('repository', 'other/orbita'), ('snapshot_main', 'f' * 40),
                                         ('authorized', True), ('allow_partial_handoff', True)])
def test_queue_rejects_changed_scope_binding(field, value):
    with pytest.raises(RuntimeError, match='unexpected offline scope packet'):
        verify_profile_queue.orbita_scope_digests(scope_packet() | {field: value})


def test_queue_rejects_ambiguous_issue_scope():
    packet = scope_packet()
    packet['profiles'].append(packet['profiles'][0])
    with pytest.raises(RuntimeError, match='one scope per issue'):
        verify_profile_queue.orbita_scope_digests(packet)


def test_profile_survives_process_death_after_claim_without_workspace(tmp_path):
    for crash, expected in [('claim', 81), ('none', 0)]:
        process = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_profile_cycle',
            '--worker', '--root', str(tmp_path), '--crash', crash], capture_output=True, text=True, timeout=120)
        assert process.returncode == expected, process.stderr[-4000:] + process.stdout[-2000:]


def test_two_issues_and_another_profile_use_one_controller_without_manual_handoff(tmp_path):
    from tools.orbita_operator_packet import packet_for
    from tools.verify_orbita_postgres import IMAGES
    execution = packet_for('a' * 40, 'sha256:' + 'a' * 64, '1' * 32,
                           dict.fromkeys(IMAGES, 'sha256:' + 'b' * 64))
    packet_path = tmp_path / 'packet.json'
    packet_path.write_text(json.dumps(dict(packet=execution, digest=fingerprint(execution))))
    process = subprocess.run([sys.executable, '-B', '-m', 'tools.orbita_operator', 'queue-packet', 'rehearse',
        '--root', str(tmp_path), '--packet', str(packet_path)], capture_output=True, text=True, timeout=240,
        env=os.environ | dict(SETUPAIV2_QUEUE_OPERATOR_COMMIT=execution['operator_commit'],
                              SETUPAIV2_QUEUE_RUNTIME_IMAGE=execution['runtime_image']))
    assert process.returncode == 0, process.stderr[-4000:] + process.stdout[-2000:]
    report = json.loads(process.stdout)
    assert report['completed'] == {'fixture/orbita': 2, 'fixture/fortune': 1}
    assert report['dispatches'] == 1
    first, second, _ = report['reports']
    packet = scope_packet()
    for run, scope in zip((first, second), packet['profiles'], strict=True):
        assert run['constraints'] == ['offline', fingerprint([packet['repository'], packet['snapshot_main'], scope]),
                                      fingerprint(execution)]
        assert run['execution_packet'] == fingerprint(execution)
        assert run['budget']['binding']['packet'] == fingerprint(execution)
        assert run['budget']['ci']['used'] < execution['limits']['ci_seconds_per_task']
        assert run['budget']['ci']['since'] is None
        bound = run['claim_profile']
        assert bound['profile'] == scope
        assert bound['claim']['number'] == scope['issue']
        assert bound['revision'] == run['base']
        assert bound['live_authorized'] is False
    assert first['task']['issue_number'] == 21
    assert first['counts']['20']['effects']['close'] == 1
    assert not first['counts']['21']['requests']
    assert not second['task'] and second['counts']['21']['effects']['claim'] == 1
    assert second['base'] == first['merge']
    assert second['claim_profile']['predecessor'] == first['claim_profile']['claim']['run_id']
    assert second['claim_profile']['predecessor_digest']
