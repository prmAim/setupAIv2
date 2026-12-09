"""Sealed, disabled execution inputs for the two-Issue Orbita queue.

There are no live adapters here. The packet is consumed by offline staging and
the native-controller rehearsal; a launch request stops before constructing IO.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from tools.cycle_recovery import canonical, fingerprint
from tools.deerflow_skills import bundle_digest
from tools.orbita_operator_queue import PACKET_DIGEST, REVISION, TREE, ScopeStop, profiles
from tools.orbita_runner import IT_RUNNER_IMAGE
from tools.orbita_pilot_worker import PilotStop
from tools.select_issue import Diagnostic, unique_object

REPOSITORY = 'prmAim/orbita'
OWNER = 35400207
ISSUES = {
    20: ('I_kwDOVnKgh88AAAABfC3pEw', 'ea247855103f43b539c260348a727001dff799b542c412bce2258b6dbb649799'),
    21: ('I_kwDOVnKgh88AAAABfC3xRw', '51d64d975eb087c59a41a6e3fc15297fceaf73517a235742c77745d9ff5bc4e8'),
}
POLICY = dict(schema=1, name='orbita-exact-tree-it-v1', independent_review=True,
    preserve_tests=True, allow_new_paths=False, allow_mode_changes=False,
    allow_build_changes=False, grant_seconds=3600, stages=['targeted', 'full'],
    network='internal', host_mounts=False, credentials=False,
    privileged_engine=True, unknown_outcome='stop')
LIMITS = dict(tasks=2, implementations_per_task=1, repairs_per_task=2,
    seconds_per_task=3600, ci_seconds_per_task=1800, total_seconds=7200,
    transfer_unused_budget=False, partial_handoff=False)
PAIR_LIMITS = LIMITS | dict(seconds_per_task=5400, total_seconds=10800)


def pair_packet_for(disabled, *, source_digest, body_hashes=None):
    """New policy binding, never a grant or a flag enabling a legacy packet."""
    if disabled.get('schema') != 1:
        raise ScopeStop('queue_packet_invalid')
    validate(disabled)
    if not re.fullmatch('[a-f0-9]{64}', str(source_digest)):
        raise ScopeStop('queue_source_digest_invalid')
    hashes = body_hashes if body_hashes is not None else [t['body_sha256'] for t in disabled['tasks']]
    if not isinstance(hashes, list) or len(hashes) != 2 or any(
            not re.fullmatch('[a-f0-9]{64}', str(value)) for value in hashes):
        raise ScopeStop('queue_body_hash_invalid')
    return json.loads(canonical(disabled | dict(schema=2, policy='orbita-pair-admission-v2',
        source_digest=source_digest, limits=PAIR_LIMITS,
        allowed_effects=['claim', 'model', 'review', 'it', 'publication', 'merge', 'ci', 'closeout', 'dispatch'],
        tasks=[task | dict(body_sha256=digest) for task, digest in zip(disabled['tasks'], hashes, strict=True)])))


def skill_pin():
    root = Path(__file__).resolve().parent.parent / 'infra/deerflow/engineering-skills'
    if not root.exists():
        root = Path('/bundle')
    return bundle_digest(root)


def packet_for(commit, image, first_run, engine_image_ids):
    from tools.verify_orbita_postgres import ENGINE, IMAGES
    if (not re.fullmatch('[a-f0-9]{40}', str(commit))
            or not re.fullmatch('sha256:[a-f0-9]{64}', str(image))
            or not re.fullmatch('[a-f0-9]{32}', str(first_run))
            or not isinstance(engine_image_ids, dict) or set(engine_image_ids) != set(IMAGES)
            or any(not re.fullmatch('sha256:[a-f0-9]{64}', str(v)) for v in engine_image_ids.values())):
        raise ScopeStop('queue_packet_pin_invalid')
    second_run = fingerprint([first_run, REPOSITORY, 21])[:32]
    packet = dict(schema=1, repository=REPOSITORY, repository_id=1450352775, owner=OWNER,
        operator_commit=commit, runtime_image=image, skills_bundle=skill_pin(),
        initial_revision=REVISION, initial_tree=TREE, scopes_digest=PACKET_DIGEST,
        runner_image=IT_RUNNER_IMAGE, engine_image=ENGINE, engine_images=engine_image_ids,
        selection=dict(order='number_ascending', base='main', trusted_user_ids=[OWNER]),
        authorized=False, live_budget=0, it_authorized=False, night_enabled=False,
        limits=LIMITS, it_policy=POLICY,
        main_ci={'411235444': '.github/workflows/ci.yml', '420351990': '.github/workflows/java.yml'},
        tasks=[dict(issue=n, run=run, node_id=ISSUES[n][0], body_sha256=ISSUES[n][1],
                    base='initial' if n == 20 else 'confirmed_predecessor_merge',
                    predecessor=None if n == 20 else first_run, profile=scope)
               for n, run, scope in zip((20, 21), (first_run, second_run), profiles(), strict=True)])
    return json.loads(canonical(packet))


def validate(packet):
    try:
        expected = packet_for(packet['operator_commit'], packet['runtime_image'], packet['tasks'][0]['run'],
                              packet['engine_images'])
        if packet.get('schema') == 2:
            expected = pair_packet_for(expected, source_digest=packet['source_digest'],
                                       body_hashes=[t['body_sha256'] for t in packet['tasks']])
        if canonical(packet) != canonical(expected):
            raise ScopeStop('queue_packet_changed')
    except (KeyError, IndexError, TypeError):
        raise ScopeStop('queue_packet_invalid') from None
    return packet


def read_packet(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
        raise ScopeStop('queue_packet_file_invalid')
    envelope = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    if (not isinstance(envelope, dict) or set(envelope) != {'packet', 'digest'}
            or envelope['digest'] != fingerprint(envelope['packet'])):
        raise ScopeStop('queue_packet_digest_changed')
    return validate(envelope['packet'])


def task_for(packet, number):
    validate(packet)
    return next((task for task in packet['tasks'] if task['issue'] == number), None)


def verify_sources(packet, rows):
    """Read-only snapshot check; live eligibility must be checked again at claim."""
    if len(rows) != 2:
        raise ScopeStop('queue_issue_snapshots_missing')
    for row, task in zip(rows, packet['tasks'], strict=True):
        if (not isinstance(row, dict) or not isinstance(row.get('body'), str)
                or row.get('number') != task['issue'] or row.get('node_id') != task['node_id']
                or row.get('repository_url') != 'https://api.github.com/repos/' + REPOSITORY
                or row.get('state') != 'open' or row.get('assignees') != []
                or sha256(row['body'].encode()).hexdigest() != task['body_sha256']):
            raise ScopeStop('queue_issue_snapshot_changed')


def local_revision():
    root = Path(__file__).resolve().parent.parent
    def git(*args):
        env = {k: os.environ[k] for k in ('PATH', 'SystemRoot') if k in os.environ}
        env.update(GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1', GIT_NO_REPLACE_OBJECTS='1',
                   GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                              text=True, check=True, timeout=30, env=env).stdout.strip()
    if git('status', '--porcelain', '--untracked-files=normal'):
        raise ScopeStop('queue_operator_source_dirty')
    return git('rev-parse', 'HEAD')


def main(argv=None, *, pair_ports=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare')
    prepare.add_argument('--output', required=True, type=Path)
    prepare.add_argument('--run', required=True)
    prepare.add_argument('--runtime-image', required=True)
    prepare.add_argument('--issue20', required=True, type=Path)
    prepare.add_argument('--issue21', required=True, type=Path)
    prepare.add_argument('--engine-image-ids', required=True, type=Path)
    for action in ('inspect', 'launch'):
        command = sub.add_parser(action)
        command.add_argument('--packet', required=True, type=Path)
        if action == 'launch':
            command.add_argument('--state', type=Path)
    for action in ('rehearse', 'rehearse-host', 'rehearse-candidate', 'rehearse-candidate-host',
                   'rehearse-completion', 'rehearse-completion-host', 'rehearse-pair', 'rehearse-pair-host'):
        rehearse = sub.add_parser(action)
        rehearse.add_argument('--packet', required=True, type=Path)
        rehearse.add_argument('--root', required=True, type=Path)
        if action in ('rehearse-pair', 'rehearse-pair-host'):
            from tools.verify_profile_queue_pair import SCENARIOS, CRASHES
            rehearse.add_argument('--scenario', choices=SCENARIOS, default='merge-merge')
            rehearse.add_argument('--crash', choices=CRASHES, default='none')
        if action in ('rehearse-completion', 'rehearse-completion-host'):
            from tools.verify_profile_queue_completion import SCENARIOS
            rehearse.add_argument('--scenario', choices=SCENARIOS, default='current')
    args = parser.parse_args(argv)
    try:
        if args.action == 'prepare':
            packet = packet_for(local_revision(), args.runtime_image, args.run,
                                json.loads(args.engine_image_ids.read_bytes(), object_pairs_hook=unique_object))
            rows = [json.loads(path.read_bytes(), object_pairs_hook=unique_object)
                    for path in (args.issue20, args.issue21)]
            verify_sources(packet, rows)
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(canonical(dict(packet=packet, digest=fingerprint(packet))) + '\n')
        else:
            packet = read_packet(args.packet)
            if args.action == 'launch' and packet['schema'] == 2:
                from tools.orbita_pair_admission import launch_pair
                if args.state is None:
                    raise ScopeStop('queue_admission_state_required')
                if pair_ports is None:
                    from tools.orbita_pair_runtime import default_pair_ports
                    pair_ports = default_pair_ports(packet)
                result = launch_pair(packet, args.state, ports=pair_ports)
                print(canonical(result))
                return 0 if result['status'] in ('ready', 'candidate_prepared') else 1
            if args.action not in ('rehearse', 'rehearse-candidate', 'rehearse-completion', 'rehearse-pair') and packet['operator_commit'] != local_revision():
                raise ScopeStop('queue_operator_revision_changed')
        if args.action in ('rehearse', 'rehearse-candidate', 'rehearse-completion', 'rehearse-pair'):
            # The trusted host mounts git archive(operator_commit) read-only and
            # passes its revision; the runtime has no Git or host checkout access.
            if (os.environ.get('SETUPAIV2_QUEUE_OPERATOR_COMMIT') != packet['operator_commit']
                    or os.environ.get('SETUPAIV2_QUEUE_RUNTIME_IMAGE') != packet['runtime_image']):
                raise ScopeStop('queue_operator_revision_changed')
            if args.action == 'rehearse-pair':
                from tools.verify_profile_queue_pair import rehearse
                print(canonical(rehearse(args.root / 'orbita' / 'pair', packet, args.scenario, crash=args.crash)))
                return 0
            if args.action == 'rehearse-candidate':
                from tools.verify_profile_queue_candidate import rehearse
                print(canonical(rehearse(args.root / 'orbita' / 'candidate', packet)))
                return 0
            if args.action == 'rehearse-completion':
                from tools.verify_profile_queue_completion import rehearse
                print(canonical(rehearse(args.root / 'orbita' / 'completion', packet, args.scenario)))
                return 0
            from tools.verify_profile_queue import main as rehearsal
            rehearsal(['--root', str(args.root), '--packet', str(args.packet)])
            return 0
        if args.action in ('launch', 'rehearse-host', 'rehearse-candidate-host', 'rehearse-completion-host', 'rehearse-pair-host'):
            from tools.orbita_operator_launch import launch_queue
            return launch_queue(args, packet, offline=args.action != 'launch')
        print(canonical(dict(status='passed', packet=fingerprint(packet), authorized=False,
                             tasks=[t['issue'] for t in packet['tasks']])))
        return 0
    except (ScopeStop, PilotStop) as error:
        reason = str(error)
    except (Diagnostic, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        reason = 'queue_packet_input_unconfirmed'
    print(canonical(dict(status='stopped', reason=reason, authorized=False)))
    return 1


if __name__ == '__main__':
    sys.exit(main())
