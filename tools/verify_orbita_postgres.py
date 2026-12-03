"""Offline IT acceptance for the explicitly reviewed Orbita trees.

Disposable DinD is privileged. Never expose it to proposed edits. Its private
network has no egress and the host engine socket is never mounted.
"""
import argparse
import base64
import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from tools.orbita_runner import CAPITAL_COMMANDS, COMMANDS, CURRENCY_COMMANDS, ORDERING_COMMANDS, IT_RUNNER_IMAGE, reviewed_it_run, run
from tools.project_gate import tree_id
from tools.orbita_pilot_worker import broker_command

ENGINE = 'sha256:3ef33f2e220b79ed3ef3b99d81746f06f306cd6340e2cb7331d17ae996e74cb6'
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


def verify(bundle, *, capital_only=False, ordering_only=False, currency_only=False, deadline=None):
    files = {k: base64.b64decode(v, validate=True) for k, v in bundle['files'].items()}
    commands = ORDERING_COMMANDS if ordering_only else CAPITAL_COMMANDS if capital_only else COMMANDS
    if currency_only:
        commands = CURRENCY_COMMANDS
    if not reviewed_it_run(tree_id(files, bundle['modes']), commands):
        raise ValueError('reviewed Orbita tree required')
    name = 'orbita-it-' + uuid.uuid4().hex
    def timeout(seconds):
        return deadline.timeout(seconds) if deadline is not None else seconds

    def docker(*args, cleanup=False, **kwargs):
        return broker_command(['docker', *args], deadline=deadline, cleanup=cleanup, timeout=180, **kwargs)
    with tempfile.TemporaryDirectory() as tmp:
        archive = str(Path(tmp) / 'images.tar')
        docker('image', 'save', '-o', archive, *IMAGES)
        try:
            docker('network', 'create', '--internal', name)
            try:
                docker('run', '-d', '--pull=never', '--privileged', '--network', name,
                       '--name', name, '--network-alias', 'engine', '-e', 'DOCKER_TLS_CERTDIR=',
                       ENGINE, 'dockerd', '--host=unix:///var/run/docker.sock',
                       '--host=tcp://0.0.0.0:2375', '--tls=false')
                for _ in range(30):
                    if broker_command(['docker', 'exec', name, 'docker', 'info'], deadline=deadline,
                                      capture_output=True, check=False, timeout=10).returncode == 0:
                        break
                    time.sleep(timeout(1))
                else:
                    raise RuntimeError('isolated Docker engine unavailable')
                with open(archive, 'rb') as stream:
                    docker('exec', '-i', name, 'docker', 'load', stdin=stream)
                result = run(files, bundle['modes'], IT_RUNNER_IMAGE, it_network=name,
                             commands=commands, deadline=deadline)
                return check_it_coverage(result, files) if commands == COMMANDS else result
            finally:
                docker('rm', '-fv', name, cleanup=True)
        finally:
            docker('network', 'rm', name, cleanup=True)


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
