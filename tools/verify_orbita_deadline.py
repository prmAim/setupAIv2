"""Offline Linux worker-to-broker acceptance using the real Orbita runner lifecycle."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from unittest.mock import patch
import uuid

from tools import orbita_pilot_worker as pilot
from tools import orbita_runner
from tools.cycle_recovery import Recovery
from tools.docker_gate import REFERENCE


# Only this fixture shortens the hour-long worker budget.
PROBE_SECONDS = 15
DATABASE = '/tmp/window.sqlite'


def worker(run_id):
    with patch.object(pilot, 'RUN_SECONDS', PROBE_SECONDS):
        window = pilot.PilotWindow.for_controller(Recovery(DATABASE), run_id)
        deadline = window.runner_deadline()
        print(json.dumps(dict(run=run_id, start=window.recovery.progress(window.key)['start'],
                              deadline=asdict(deadline))), flush=True)


def removed_runner(events, name, present, cleanup_delay):
    actions = ('create', 'start', 'die', 'destroy')
    rows = [row for row in events if row['Actor']['Attributes'].get('name') == name and row['Action'] in actions]
    if present or [row['Action'] for row in rows] != list(actions):
        raise ValueError('runner lifecycle or final absence unconfirmed')
    # The runner grants its cleanup command up to 30 s after expiration.
    if not 0 <= cleanup_delay <= 35 or rows[2]['Actor']['Attributes'].get('exitCode') != '137':
        raise ValueError('timely forced termination unconfirmed')
    identities = {row['Actor']['ID'] for row in rows}
    if len(identities) != 1 or not re.fullmatch('[0-9a-f]{64}', next(iter(identities))):
        raise ValueError('runner identity changed')
    return identities.pop()


def verify():
    if not hasattr(time, 'CLOCK_BOOTTIME'):
        raise RuntimeError('run the broker on a Linux Docker host')
    run_id = uuid.uuid4()
    name = 'setupai-orbita-offline-' + run_id.hex
    source = Path(__file__).resolve().parents[1] / 'tools'
    with tempfile.TemporaryDirectory() as config:
        def docker(*args):
            return subprocess.run(['docker', '--host', 'unix:///var/run/docker.sock', '--config', config, *args],
                                  env={'PATH': os.defpath}, capture_output=True, text=True, check=True,
                                  timeout=60).stdout.strip()

        image = docker('image', 'inspect', '--format', '{{.Id}}', REFERENCE)
        received = json.loads(docker('run', '--rm', '--pull=never', '--network=none', '--read-only',
            '--cap-drop=ALL', '--security-opt=no-new-privileges', '--user=65534:65534', '--pids-limit=32',
            '--memory=128m', '--tmpfs=/tmp:rw,nosuid,nodev,size=16m', '--env=PYTHONPATH=/probe',
            '--mount', f'type=bind,source={source},target=/probe/tools,readonly', '--entrypoint=python3', image,
            '-B', '-m', 'tools.orbita_pilot_worker', DATABASE, run_id.hex,
            'python3', '-B', '-m', 'tools.verify_orbita_deadline', '--worker', run_id.hex))
        deadline = pilot.RunnerDeadline(**received['deadline'])
        if (received['run'] != run_id.hex or deadline.expires != received['start'] + PROBE_SECONDS
                or not 0 < deadline.timeout(pilot.RUN_SECONDS) <= PROBE_SECONDS):
            raise ValueError('worker deadline changed in transit')

        since = str(int(time.time()) - 1)
        try:
            # Fix only the generated resource name so Docker can independently attest its lifecycle.
            with patch.object(orbita_runner, 'uuid', wraps=uuid) as names:
                names.uuid4.return_value = run_id
                orbita_runner.run({'fixture': b'offline'}, {'fixture': '100644'}, image,
                    commands=(('.', ('python3', '-c', 'import time; time.sleep(90)')),),
                    deadline=deadline)
        except pilot.PilotStop as exc:
            if str(exc) != 'pilot_deadline_exceeded':
                raise
        else:
            raise RuntimeError('runner returned without worker deadline expiry')

        cleanup_delay = time.clock_gettime(time.CLOCK_BOOTTIME) - deadline.expires
        output = docker('events', '--since', since, '--until', str(int(time.time()) + 1),
                        '--filter', 'type=container', '--filter', 'container=' + name, '--format', '{{json .}}')
        events = [json.loads(line) for line in output.splitlines()]
        present = docker('ps', '--all', '--quiet', '--no-trunc', '--filter', 'name=^/' + name + '$').splitlines()
        cid = removed_runner(events, name, present, cleanup_delay)
    return dict(status='passed', run=run_id.hex, worker_start=received['start'],
                broker_deadline=asdict(deadline), runner=cid, stop_reason='pilot_deadline_exceeded',
                cleanup_delay_seconds=cleanup_delay, exit_code=137, events=['create', 'start', 'die', 'destroy'], present_after_cleanup=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', metavar='RUN')
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
    else:
        print(json.dumps(verify()))
