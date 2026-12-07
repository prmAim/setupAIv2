"""Offline IT acceptance for the explicitly reviewed Orbita trees.

Disposable DinD is privileged. Proposed edits require an exact-tree safety
review and a broker-owned IT-only grant. The internal network is not a kernel
security boundary; the host engine socket is never mounted.
"""
import argparse
import base64
from contextlib import contextmanager
import json
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from tools.orbita_runner import CAPITAL_COMMANDS, COMMANDS, CURRENCY_COMMANDS, ORDERING_COMMANDS, IT_RUNNER_IMAGE, reviewed_it_run, run
from tools.project_gate import tree_id
from tools.orbita_pilot_worker import broker_command

ENGINE = 'docker@sha256:3ef33f2e220b79ed3ef3b99d81746f06f306cd6340e2cb7331d17ae996e74cb6'
IMAGES = ['postgres:17.11', 'postgres:17.11-alpine', 'testcontainers/ryuk:0.14.0']


def check_it_coverage(result, files):
    verify_stage = result['stages'][-1]
    expected = {p.removeprefix('backend/src/test/java/').removesuffix('.java').replace('/', '.')
                for p in files if p.startswith('backend/src/test/java/') and p.endswith('IT.java')}
    reports = [r for r in verify_stage['test_reports'] if r['kind'] == 'failsafe-reports']
    observed = {r['name'].removeprefix('TEST-').removesuffix('.xml') for r in reports}
    result['missing_it_classes'] = sorted(expected - observed)
    if not expected or result['missing_it_classes']:
        result['status'] = 'failed'
    return result


def docker_command(deadline, *args, cleanup=False, timeout=180, **kwargs):
    if deadline is not None and os.name == 'posix':
        # Match the local endpoint used by the mount-free Orbita runner.
        with tempfile.TemporaryDirectory() as config:
            return broker_command(['docker', '--host', 'unix:///var/run/docker.sock', '--config', config, *args],
                                  env={'PATH': os.defpath}, deadline=deadline, cleanup=cleanup, timeout=timeout, **kwargs)
    return broker_command(['docker', *args], deadline=deadline, cleanup=cleanup, timeout=timeout, **kwargs)


@contextmanager
def it_engine(deadline, *, command=docker_command):
    """Own the disposable engine and internal network for one trusted broker operation."""
    name = 'orbita-it-' + uuid.uuid4().hex
    try:
        command(deadline, 'network', 'create', '--internal', name)
        try:
            command(deadline, 'run', '-d', '--pull=never', '--privileged', '--network', name,
                           '--name', name, '--network-alias', 'engine', '-e', 'DOCKER_TLS_CERTDIR=',
                           ENGINE, 'dockerd', '--host=unix:///var/run/docker.sock',
                           '--host=tcp://0.0.0.0:2375', '--tls=false')
            for _ in range(30):
                if command(deadline, 'exec', name, 'docker', 'info', timeout=10,
                                  capture_output=True, check=False).returncode == 0:
                    break
                time.sleep(deadline.timeout(1) if deadline is not None else 1)
            else:
                raise RuntimeError('isolated Docker engine unavailable')
            yield name
        finally:
            command(deadline, 'rm', '-fv', name, cleanup=True)
    finally:
        command(deadline, 'network', 'rm', name, cleanup=True)


def verify(bundle, *, capital_only=False, ordering_only=False, currency_only=False, backend_only=False, deadline=None):
    files = {k: base64.b64decode(v, validate=True) for k, v in bundle['files'].items()}
    commands = ORDERING_COMMANDS if ordering_only else CAPITAL_COMMANDS if capital_only else COMMANDS
    if currency_only:
        commands = CURRENCY_COMMANDS
    if backend_only:
        commands = COMMANDS[-1:]
    result = run_reviewed(files, bundle['modes'], commands, deadline=deadline)
    if result['status'] == 'passed' and (commands == COMMANDS or backend_only):
        return check_it_coverage(result, files)
    return result


def run_reviewed(files, modes, commands, *, deadline, admission=None):
    tree = tree_id(files, modes)
    if admission is not None:
        from tools.orbita_operator_it_policy import ITAdmission
        if not isinstance(admission, ITAdmission):
            raise ValueError('invalid IT admission')
        admission.check(tree, commands, IT_RUNNER_IMAGE)
        deadline = admission.deadline(deadline)
    elif not reviewed_it_run(tree, commands):
        raise ValueError('reviewed Orbita tree required')
    with tempfile.TemporaryDirectory() as tmp:
        archive = str(Path(tmp) / 'images.tar')
        def control(deadline, *args, **kwargs):
            if not kwargs.get('capture_output'):
                kwargs['stdout'] = subprocess.DEVNULL
            return docker_command(deadline, *args, **kwargs)
        def pinned_images():
            if admission is not None:
                admission.check(tree, commands, IT_RUNNER_IMAGE)
                context = json.loads(admission.context_json)
                if context['engine_image'] != ENGINE:
                    raise ValueError('IT engine image changed')
                for tag, expected in context['engine_images'].items():
                    actual = control(deadline, 'image', 'inspect', '--format', '{{.Id}}', tag,
                                     capture_output=True).stdout.decode().strip()
                    if actual != expected:
                        raise ValueError('IT dependency image changed')
        pinned_images()
        control(deadline, 'image', 'save', '-o', archive, *IMAGES)
        pinned_images()
        with it_engine(deadline, command=control) as name:
            with open(archive, 'rb') as stream:
                control(deadline, 'exec', '-i', name, 'docker', 'load', stdin=stream)
            return run(files, modes, IT_RUNNER_IMAGE, it_network=name, commands=commands, deadline=deadline,
                       **(dict(admission=admission) if admission is not None else {}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--capital-only', action='store_true')
    scope.add_argument('--ordering-only', action='store_true')
    scope.add_argument('--currency-only', action='store_true')
    args = parser.parse_args()
    result = verify(json.loads(args.bundle.read_text()), capital_only=args.capital_only, ordering_only=args.ordering_only, currency_only=args.currency_only)
    args.output.write_text(json.dumps(result, indent=2))
    print(result['status'])
    raise SystemExit(result['status'] != 'passed')
