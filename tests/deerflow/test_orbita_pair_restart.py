"""Real process restart through the operator CLI; external services stay synthetic."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from test_orbita_pair_candidate import pair_fixture
from tools import orbita_operator
from tools.cycle_recovery import fingerprint


def worker(root, action):
    with tempfile.TemporaryDirectory(dir=root) as fixture_dir, pytest.MonkeyPatch.context() as patch:
        packet, ports, remote, observed, runners, _ = pair_fixture(Path(fixture_dir), patch)
        remote_file = root / 'remote.json'
        if remote_file.exists():
            saved = json.loads(remote_file.read_text())
            remote.comments, remote.effects = saved['comments'], saved['effects']
        post = ports.post
        def durable_post(*args):
            result = post(*args)
            remote_file.write_text(json.dumps(dict(comments=remote.comments, effects=remote.effects)))
            if action == 'crash':
                os._exit(19)
            return result
        ports.post = durable_post
        packet_path = root / 'packet.json'
        packet_path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
        history = root / 'corrections.json'
        corrections = json.loads(history.read_text()) if history.exists() else []
        ports.candidate['corrections'] = corrections
        if action == 'fourth':
            corrections.append(dict(tree=corrections[-1]['tree'], feedback='Fourth attempt'))
        for index in range(3 if action == 'budget' else 1):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_path),
                                            '--state', str(root / 'entry.sqlite')], pair_ports=ports)
            result = json.loads(output.getvalue())
            if action == 'budget' and index < 2:
                corrections.append(dict(tree=result['candidate']['tree'], feedback=f'Correction {index}'))
        history.write_text(json.dumps(corrections))
        print(json.dumps(dict(code=code, result=result,
                              model_calls=len(ports.http_calls), effects=remote.effects, runners=runners)))


@pytest.mark.parametrize('crash', [False, True])
def test_operator_resumes_in_new_process_without_repeating_claim_or_model(tmp_path, crash):
    command = [sys.executable, '-B', '-c',
               'from test_orbita_pair_restart import worker; from pathlib import Path; import sys; '
               'worker(Path(sys.argv[1]), sys.argv[2])', str(tmp_path)]
    first = subprocess.run(command + ['crash' if crash else 'normal'], capture_output=True, text=True, timeout=120)
    assert first.returncode == (19 if crash else 0), first.stderr[-3000:] + first.stdout
    resumed = subprocess.run(command + ['normal'], capture_output=True, text=True, timeout=120)
    assert resumed.returncode == 0, resumed.stderr[-3000:] + resumed.stdout
    report = json.loads(resumed.stdout)
    assert report['code'] == 0 and report['result']['status'] == 'candidate_prepared', report
    assert report['effects'] == ['claim'] and report['runners'] == []
    assert report['model_calls'] == (4 if crash else 0)
    if not crash:
        assert report['result'] == json.loads(first.stdout)['result']


def test_fourth_implementation_is_refused_in_a_new_process(tmp_path):
    command = [sys.executable, '-B', '-c',
               'from test_orbita_pair_restart import worker; from pathlib import Path; import sys; '
               'worker(Path(sys.argv[1]), sys.argv[2])', str(tmp_path)]
    first = subprocess.run(command + ['budget'], capture_output=True, text=True, timeout=180)
    assert first.returncode == 0, first.stderr[-3000:] + first.stdout
    report = json.loads(first.stdout)
    assert report['code'] == 0 and report['model_calls'] == 10, report
    resumed = subprocess.run(command + ['fourth'], capture_output=True, text=True, timeout=60)
    assert resumed.returncode == 0, resumed.stderr[-3000:] + resumed.stdout
    report = json.loads(resumed.stdout)
    assert report['result']['reason'] == 'repair_budget_exhausted', report
    assert report['code'] == 1 and report['model_calls'] == 0
    assert report['effects'] == ['claim'] and report['runners'] == []
