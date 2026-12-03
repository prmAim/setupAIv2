"""Offline Linux worker-to-broker acceptance using the real Orbita runner lifecycle."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import tempfile
import time
from unittest.mock import patch
import uuid

from tools import orbita_pilot_worker as pilot
from tools import orbita_runner, verify_orbita_postgres as postgres
from tools.cycle_recovery import Recovery
from tools.docker_gate import REFERENCE


# Only this fixture shortens the hour-long worker budget.
PROBE_SECONDS = 25
TRANSIT_SECONDS = 10
DATABASE = '/tmp/window.sqlite'


def worker(run_id):
    with patch.object(pilot, 'RUN_SECONDS', PROBE_SECONDS):
        window = pilot.PilotWindow.for_controller(Recovery(DATABASE), run_id)
        deadline = window.runner_deadline()
        print(json.dumps(dict(run=run_id, start=window.recovery.progress(window.key)['start'],
                              deadline=asdict(deadline))), flush=True)


def timely_cleanup(start, finish):
    return 0 <= start <= 7 and start <= finish <= 35


def removed_runner(events, name, present, cleanup_delay, cleanup_start):
    actions = ('create', 'start', 'die', 'destroy')
    rows = [row for row in events if row['Actor']['Attributes'].get('name') == name and row['Action'] in actions]
    if present or [row['Action'] for row in rows] != list(actions):
        raise ValueError('runner lifecycle or final absence unconfirmed')
    # The runner grants its cleanup command up to 30 s after expiration.
    if not timely_cleanup(cleanup_start, cleanup_delay) or rows[2]['Actor']['Attributes'].get('exitCode') != '137':
        raise ValueError('timely forced termination unconfirmed')
    identities = {row['Actor']['ID'] for row in rows}
    if len(identities) != 1 or not re.fullmatch('[0-9a-f]{64}', next(iter(identities))):
        raise ValueError('runner identity changed')
    return dict(runner=identities.pop(), exit_code=int(rows[2]['Actor']['Attributes']['exitCode']),
                events=[row['Action'] for row in rows], present_after_cleanup=bool(present))


def it_cleanup(command, deadline):
    cleanup = []

    def observe_cleanup(bound, *args, **kwargs):
        if kwargs.get('cleanup') and args[:2] == ('rm', '-fv'):
            cleanup.append((args[-1], time.clock_gettime(time.CLOCK_BOOTTIME) - deadline.expires))
        return command(bound, *args, **kwargs)

    sleeper = None
    try:
        with postgres.it_engine(deadline, command=observe_cleanup) as name:
            engine, = json.loads(command(deadline, 'container', 'inspect', name).stdout)
            network, = json.loads(command(deadline, 'network', 'inspect', name).stdout)
            cid, nid = engine['Id'], network['Id']
            expected_image = command(deadline, 'image', 'inspect', '--format', '{{.Id}}', postgres.ENGINE).stdout.strip()
            if (not all(re.fullmatch('[0-9a-f]{64}', identity) for identity in (cid, nid))
                    or not engine['State']['Running'] or engine['Name'] != '/' + name or network['Name'] != name
                    or engine['Image'] != expected_image
                    or network['Internal'] is not True or set(network['Containers']) != {cid}
                    or set(engine['NetworkSettings']['Networks']) != {name} or engine['HostConfig']['PortBindings']
                    or any(mount['Type'] != 'volume' for mount in engine['Mounts'])):
                raise ValueError('unexpected IT engine or network')
            # Confirm the exact sleeper while the real broker still admits work.
            marker = '/tmp/setupai-deadline.pid'
            command(deadline, 'exec', '-d', name, 'sh', '-ec',
                    'echo $$ > "$1"; exec sleep 90', 'start', marker)
            probe = command(deadline, 'exec', name, 'sh', '-ec',
                'until pid=$(cat "$1" 2>/dev/null) && [ "$(cat /proc/$pid/comm)" = sleep ]; '
                'do sleep 0.1; done; echo "$pid"', 'confirm', marker, capture_output=True)
            sleeper = probe.stdout.strip()
            if not re.fullmatch('[1-9][0-9]*', sleeper):
                raise ValueError('IT workload PID unconfirmed')
            command(deadline, 'exec', name, 'sh', '-ec',
                    'while kill -0 "$1" 2>/dev/null; do sleep 1; done', 'wait', sleeper)
    except pilot.PilotStop as exc:
        if str(exc) != 'pilot_deadline_exceeded' or sleeper is None:
            raise
    else:
        raise RuntimeError('IT operation returned without expiry')
    cleanup_delay = time.clock_gettime(time.CLOCK_BOOTTIME) - deadline.expires
    (removed_name, cleanup_start), = cleanup
    if removed_name != name or not timely_cleanup(cleanup_start, cleanup_delay):
        raise ValueError('IT cleanup outside the probe time limits')
    if (command(None, 'ps', '--all', '--quiet', '--no-trunc', '--filter', 'id=' + cid).stdout.strip()
            or command(None, 'network', 'ls', '--quiet', '--no-trunc', '--filter', 'id=' + nid).stdout.strip()):
        raise ValueError('IT engine or private network remains after cleanup')
    return dict(engine=cid, network=nid, name=name, sleeper_pid=int(sleeper), internal=True,
                engine_present=False, network_present=False, cleanup_start_seconds=cleanup_start, cleanup_delay_seconds=cleanup_delay)


def verify(*, it=False):
    if not hasattr(time, 'CLOCK_BOOTTIME'):
        raise RuntimeError('run the broker on a Linux Docker host')
    run_id = uuid.uuid4()
    source = Path(__file__).resolve().parents[1] / 'tools'
    with tempfile.TemporaryDirectory() as config:
        def command(bound, *args, cleanup=False, timeout=60, **kwargs):
            kwargs.setdefault('capture_output', True)
            return pilot.broker_command(['docker', '--host', 'unix:///var/run/docker.sock', '--config', config, *args],
                                        deadline=bound, cleanup=cleanup, timeout=timeout, env={'PATH': os.defpath},
                                        text=True, **kwargs)

        def docker(*args, check=True):
            return command(None, *args, check=check).stdout.strip()

        image = docker('image', 'inspect', '--format', '{{.Id}}', REFERENCE)
        supervisor = 'setupai-deadline-worker-' + run_id.hex
        selector = 'name=^/' + supervisor + '$'
        try:
            received = json.loads(docker('run', '--rm', '--name', supervisor, '--pull=never', '--network=none', '--read-only',
                '--cap-drop=ALL', '--security-opt=no-new-privileges', '--user=65534:65534', '--pids-limit=32',
                '--memory=128m', '--tmpfs=/tmp:rw,nosuid,nodev,size=16m', '--env=PYTHONPATH=/probe',
                '--mount', f'type=bind,source={source},target=/probe/tools,readonly', '--entrypoint=python3', image,
                '-B', '-m', 'tools.orbita_pilot_worker', DATABASE, run_id.hex,
                'python3', '-B', '-m', 'tools.verify_orbita_deadline', '--worker', run_id.hex))
        finally:
            # A timed-out docker client may leave its supervisor in the daemon.
            cid = docker('ps', '--all', '--quiet', '--no-trunc', '--filter', selector)
            if cid:
                if not re.fullmatch('[0-9a-f]{64}', cid):
                    raise RuntimeError('supervisor identity unconfirmed')
                # Auto-removal can race this fallback; successful readback is decisive.
                docker('rm', '-f', cid, check=False)
                if docker('ps', '--all', '--quiet', '--filter', selector):
                    raise RuntimeError('supervisor cleanup unconfirmed')
        # Consume part of the original interval before the broker accepts the message.
        time.sleep(TRANSIT_SECONDS)
        deadline = pilot.RunnerDeadline(**received['deadline'])
        if (received['run'] != run_id.hex or deadline.expires != received['start'] + PROBE_SECONDS
                or not 0 < deadline.timeout(pilot.RUN_SECONDS) <= PROBE_SECONDS - TRANSIT_SECONDS):
            raise ValueError('worker deadline changed in transit')

        if it:
            receipt = it_cleanup(command, deadline)
            return dict(status='passed', run=run_id.hex, worker_start=received['start'],
                        broker_deadline=asdict(deadline), stop_reason='pilot_deadline_exceeded', **receipt)

        since = str(int(time.time()) - 1)
        cleanup = []
        execute = orbita_runner.broker_command

        def observe_cleanup(args, **kwargs):
            if kwargs.get('cleanup') and args[-3:-1] == ['rm', '-f']:
                cleanup.append((args[-1], time.clock_gettime(time.CLOCK_BOOTTIME) - deadline.expires))
            return execute(args, **kwargs)

        try:
            with patch.object(orbita_runner, 'broker_command', observe_cleanup):
                orbita_runner.run({'fixture': b'offline'}, {'fixture': '100644'}, image,
                    commands=(('.', ('python3', '-c', 'import time; time.sleep(90)')),),
                    deadline=deadline)
        except pilot.PilotStop as exc:
            if str(exc) != 'pilot_deadline_exceeded':
                raise
        else:
            raise RuntimeError('runner returned without worker deadline expiry')

        cleanup_delay = time.clock_gettime(time.CLOCK_BOOTTIME) - deadline.expires
        (name, cleanup_start), = cleanup
        if not re.fullmatch('setupai-orbita-offline-[0-9a-f]{32}', name):
            raise ValueError('runner name unconfirmed')
        output = docker('events', '--since', since, '--until', str(int(time.time()) + 1),
                        '--filter', 'type=container', '--filter', 'container=' + name, '--format', '{{json .}}')
        events = [json.loads(line) for line in output.splitlines()]
        present = docker('ps', '--all', '--quiet', '--no-trunc', '--filter', 'name=^/' + name + '$').splitlines()
        receipt = removed_runner(events, name, present, cleanup_delay, cleanup_start)
    return dict(status='passed', run=run_id.hex, worker_start=received['start'],
                broker_deadline=asdict(deadline), stop_reason='pilot_deadline_exceeded',
                cleanup_start_seconds=cleanup_start, cleanup_delay_seconds=cleanup_delay, **receipt)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', metavar='RUN')
    parser.add_argument('--it-engine', action='store_true')
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
    else:
        print(json.dumps(verify(it=args.it_engine)))
