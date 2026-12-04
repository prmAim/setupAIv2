"""Offline #64 acceptance. Connect the socket-free worker and trusted Linux broker via JSON lines."""
import argparse
import base64
from dataclasses import asdict
import json
import os
from pathlib import Path
import select
import sys
import time

from tools.cycle_recovery import Recovery, fingerprint
from tools.draft_orbita import OrbitaProfile, PATHS
from tools.orbita_pilot_worker import PilotWindow, RunnerDeadline, RUN_SECONDS
from tools.orbita_profile_check import broker_checks
from tools.orbita_runner import CI_WATCHER_TREE
from tools.project_gate import tree_id
from tools.select_issue import unique_object

PROFILE = OrbitaProfile('59d4190d342a4d72dd58bb6f491ca248ffdf3ff0', '050488877f665c69f6f7203ca1ab82fb2c72047d')
DATABASE = '/tmp/profile-check.sqlite'


def confirm_publication(green, evidence, files, *, red_tree=None):
    if (evidence['tree'] != green['tree'] or fingerprint(evidence['runs']) != fingerprint(green['evidence'])
            or not PROFILE.publication_evidence(evidence['runs'], evidence['tree'], files, red_tree=red_tree)):
        raise ValueError('publisher evidence differs from checked candidate')


def message():
    line = sys.stdin.buffer.readline(1_048_577)
    if len(line) > 1_048_576 or not line.endswith(b'\n'):
        raise ValueError('missing or oversized broker message')
    return json.loads(line, object_pairs_hook=unique_object)


def broker_request(stream, expires):
    """Read one request without allowing a stalled writer to retain the host broker."""
    data = bytearray()
    while len(data) <= 1_048_576:
        remaining = expires - time.clock_gettime(time.CLOCK_BOOTTIME)
        if remaining <= 0:
            raise TimeoutError('broker input deadline exceeded')
        if not select.select([stream], [], [], min(1, remaining))[0]:
            continue
        chunk = os.read(stream.fileno(), min(65536, 1_048_577 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if b'\n' in chunk:
            if len(data) <= 1_048_576 and data.endswith(b'\n'):
                return json.loads(data, object_pairs_hook=unique_object)
            break
    raise ValueError('missing or oversized broker request')


def load_bundle(path, expected):
    obj = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    files = {k: base64.b64decode(v, validate=True) for k, v in obj['files'].items()}
    if tree_id(files, obj['modes']) != expected:
        raise ValueError('unexpected probe input tree')
    return files, obj['modes']


def broker(base, candidate, modes, *, record=None):
    # Docker subprocess output must never become a protocol message.
    with os.fdopen(os.dup(1), 'w', encoding='utf8') as replies:
        os.dup2(2, 1)
        original = None
        expires = time.clock_gettime(time.CLOCK_BOOTTIME) + RUN_SECONDS
        selected = tree_id(candidate, modes)
        for tree, edits in [(PROFILE.project_tree, None),
                            (selected, json.loads(PROFILE.pack(base, candidate, modes, selected)))]:
            request = broker_request(sys.stdin.buffer, expires)
            deadline = RunnerDeadline(**request['deadline'])
            if (set(request) != {'tree', 'edits', 'deadline'} or request['tree'] != tree or request['edits'] != edits
                    or not 0 < deadline.timeout(RUN_SECONDS+1) <= RUN_SECONDS or original not in (None, deadline)):
                raise ValueError('offline broker request differs from reviewed packet')
            original = deadline
            expires = min(expires, deadline.expires)
            reports = broker_checks(PROFILE, base, modes, tree, edits, deadline=deadline)
            if record is not None:
                name, data = ('red.json', reports['reproduction']) if edits is None else ('green.json', reports)
                with (record / name).open('x', encoding='utf-8') as stream:
                    json.dump(data, stream)
            print(json.dumps(dict(binding=fingerprint(request), reports=reports)), file=replies, flush=True)


def worker(root, run, base, candidate, modes, *, replay=False):
    from deerflow.config.app_config import AppConfig
    from tools.deerflow_engineering import NativeEngineeringRole
    from tools.deerflow_platform import codex_model_config
    from tools.orbita_project import assemble_orbita

    if Path('/var/run/docker.sock').exists():
        raise ValueError('controller has daemon access')
    window = PilotWindow.for_controller(Recovery(DATABASE), run)
    packet = json.loads((root / 'snapshot.json').read_bytes())
    role_root = Path('/bundle')
    config = AppConfig.model_validate(dict(models=[codex_model_config('gpt-5.4')], llm_call=dict(retry_max_attempts=1),
        skills=dict(path='/bundle/skills', container_path='/bundle/skills'),
        sandbox=dict(use='deerflow.sandbox.local:LocalSandboxProvider')))
    role = NativeEngineeringRole(role_root, role_root / 'profiles/activation.json', config)
    files = base
    selected = tree_id(candidate, modes)

    def snapshot():
        tree = tree_id(files, modes)
        # The candidate has no published commit. The fixture head is local to this probe.
        return dict(tree=tree, head=PROFILE.revision if files is base else 'c'*40)

    def exchange(tree, edits, *, deadline):
        if replay:
            deadline.timeout(1)
            if tree == PROFILE.project_tree and edits is None:
                return {'reproduction': json.loads((root / 'red.json').read_bytes())}
            if tree != selected or edits != json.loads(PROFILE.pack(base, candidate, modes, tree)):
                raise ValueError('unexpected replay request')
            return json.loads((root / 'green.json').read_bytes())
        request = dict(tree=tree, edits=edits, deadline=asdict(deadline))
        print(json.dumps(request), flush=True)
        reply = message()
        if reply['binding'] != fingerprint(request):
            raise ValueError('broker reply binding changed')
        return reply['reports']

    project = assemble_orbita(profile=PROFILE, selection=dict(repo=PROFILE.repo, base=PROFILE.base),
        policy=dict(merge=False), owner=packet['owner'], goal=dict(repository=PROFILE.repo, issue_number=64,
        revision=PROFILE.revision, goal='Orbita CI watcher', criteria=packet['criteria'], constraints=[], decisions=[]),
        identity=dict(repository_id=packet['repository_id'], issue_node_id=packet['issue_node_id']),
        issue_body='', checked=[], token='offline', journal=Path('/tmp/draft.sqlite'), baseline=base, file_modes=modes,
        role=role, tools=[], files=lambda: files, snapshot=snapshot, check_broker=exchange, review=None, remote=None,
        workflows={}, ci_request=None, evidence=None, permission=lambda *_: False)
    red = project.check(deadline=window.runner_deadline())
    if red['status'] != 'failure' or red['tree'] != PROFILE.project_tree:
        raise ValueError('missing baseline RED')
    files = candidate
    green = project.check(deadline=window.runner_deadline())
    if green['status'] != 'success' or green['tree'] != selected:
        raise ValueError('missing candidate GREEN')
    draft = project.draft.with_candidate(base, candidate, modes,
        dict(tree=green['tree'], checks=[green], pr_body='offline probe'))
    evidence = draft.prepared['evidence']
    confirm_publication(green, evidence, candidate, red_tree=draft.prepared.get('red_tree'))
    return dict(status='passed', mode='receipt_replay' if replay else 'linux_broker',
                deadline=asdict(window.runner_deadline()), base=red['tree'], tree=evidence['tree'],
                files=len(candidate), red=red['evidence']['reproduction']['container'],
                receipts={k: dict(container=v['container'], tree=v['tree'], exits=[s['exit'] for s in v['stages']])
                          for k, v in evidence['runs'].items()}, publisher_accepted=True, live=False)


def probe_inputs(root, *, alternative):
    base, modes = load_bundle(root / 'base.json', PROFILE.project_tree)
    candidate, current_modes = load_bundle(root / 'candidate.json', CI_WATCHER_TREE)
    if current_modes != modes:
        raise ValueError('file modes changed')
    if alternative:
        source = candidate[PATHS[0]]
        candidate[PATHS[0]] = source.replace(b'    completed = {}\n    while True:',
            b'    while True:\n        completed = {}').replace(b'            completed.pop(workflow, None)\n', b'')
        if tree_id(candidate, modes) == CI_WATCHER_TREE:
            raise ValueError('alternative fixture unchanged')
    return base, candidate, modes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('worker', 'broker', 'replay'))
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--run')
    parser.add_argument('--alternative', action='store_true', help='exercise a per-poll result dictionary')
    parser.add_argument('--record', type=Path, help='broker only: save receipts in an existing output directory')
    args = parser.parse_args()
    base, candidate, modes = probe_inputs(args.input, alternative=args.alternative)
    if args.mode == 'broker':
        broker(base, candidate, modes, record=args.record)
    else:
        if args.record:
            parser.error('--record requires broker mode')
        result = worker(args.input, args.run, base, candidate, modes, replay=args.mode == 'replay')
        print(json.dumps(result), file=sys.stderr if args.mode == 'worker' else sys.stdout, flush=True)


if __name__ == '__main__':
    main()
