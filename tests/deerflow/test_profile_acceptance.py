"""Acceptance runs the same public profile interface in fresh processes."""
import subprocess
import sys
import json
from pathlib import Path
from tools import verify_profile_queue
from tools.cycle_recovery import fingerprint


def test_profile_survives_process_death_after_claim_without_workspace(tmp_path):
    for crash, expected in [('claim', 81), ('none', 0)]:
        process = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_profile_cycle',
            '--worker', '--root', str(tmp_path), '--crash', crash], capture_output=True, text=True, timeout=120)
        assert process.returncode == expected, process.stderr[-4000:] + process.stdout[-2000:]


def test_two_issues_and_another_profile_use_one_controller_without_manual_handoff(tmp_path):
    process = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_profile_queue',
        '--root', str(tmp_path)], capture_output=True, text=True, timeout=240)
    assert process.returncode == 0, process.stderr[-4000:] + process.stdout[-2000:]
    report = json.loads(process.stdout)
    assert report['completed'] == {'fixture/orbita': 2, 'fixture/fortune': 1}
    assert report['dispatches'] == 1
    first, second, _ = report['reports']
    packet = json.loads(Path(verify_profile_queue.__file__).with_name('verify_profile_queue_scopes.json').read_text())
    scopes = {p['issue']: p for p in packet['profiles']}
    assert first['constraints'] == ['offline', fingerprint(scopes[20])]
    assert second['constraints'] == ['offline', fingerprint(scopes[21])]
    assert first['task']['issue_number'] == 21
    assert first['counts']['20']['effects']['close'] == 1
    assert not first['counts']['21']['requests']
    assert not second['task'] and second['counts']['21']['effects']['claim'] == 1
    assert second['base'] == first['merge']
