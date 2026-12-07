"""Run one explicitly granted Orbita #64 pilot using the existing controller."""
import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime
from hashlib import sha1
import json
import os
from pathlib import Path
import re
import signal
import sys
import time

from tools import cycle_closeout_https
from tools.claim_issue import ForeignComment, PacketIssue
from tools.cycle_recovery import Recovery, canonical, fingerprint
from tools.deerflow_skills import bundle_digest
from tools.draft_orbita import PATHS
from tools.draft_github import draft_commit
from tools.orbita_operator_github import OperatorGitHub
from tools import orbita_operator_recovery as resume
from tools.orbita_pilot_worker import PilotStop, PilotWindow, RunnerDeadline, RUN_SECONDS
from tools.orbita_pr_gate import CHECKS
from tools.orbita_profile_check import broker_checks
from tools.orbita_runner import CI_WATCHER_TREE, COMMANDS
from tools.profile_cycle import ProfileCycle
from tools.project_gate import tree_id
from tools.select_issue import Diagnostic, unique_object
from tools.verify_orbita_profile_check import PROFILE, broker_request, load_bundle, message

CRITERIA_DIGEST = '49b6bb05a184329532ee138c82ece54da90d4d6bf24d4a5a4f5dc74f8186b546'
GITHUB_TOKEN_PATH = Path('/run/secrets/orbita-github')


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def require_current(root, run, original):
    if granted_packet(root, run) != original:
        raise PilotStop('orbita_scope_changed')
    return True


def checked_packet(root, run, *, authorized):
    # These files belong to the operator, outside candidate and journal storage.
    try:
        grant = read_json(root / 'approval.json')
    except FileNotFoundError:
        raise PilotStop('orbita_permission_missing') from None
    if (not isinstance(grant, dict) or grant.get('authorized') is not authorized or grant.get('run') != run
            or not re.fullmatch('[0-9a-f]{32}', run)):
        raise PilotStop('orbita_permission_missing')
    packet = read_json(root / 'snapshot.json')
    if (grant != dict(authorized=authorized, run=run, packet=fingerprint(packet))
            or packet['live_authorized'] is not authorized or packet.get('selection_mode') != 'packet_issue'
            or not re.fullmatch('[0-9a-f]{40}', packet['setupai_commit'])
            or not re.fullmatch('sha256:[0-9a-f]{64}', packet['candidate_runtime_image'])
            or packet['body_digest'] != '7efe9f46a543109aa083c28af0c324817afc7f94d34427a1f8f307b6882ec600'
            or fingerprint(packet['criteria']) != CRITERIA_DIGEST
            or packet['branch_format'] != 'setupai/64-<run_id>'
            or packet['repository'] != PROFILE.repo or packet['issue_number'] != 64
            or packet['owner'] != 35400207 or packet['repository_id'] != 1450352775
            or packet['issue_node_id'] != 'I_kwDOVnKgh88AAAABk1f3UQ'
            or packet['base'] != PROFILE.revision or packet['tree'] != PROFILE.project_tree
            or packet['runner_image'] != PROFILE.image or packet['paths'] != list(PATHS)
            or packet['prior_runner_tree'] != CI_WATCHER_TREE or packet['next_issue_enabled'] is not False
            or packet['max_repairs'] != (0 if 'owner_tree' in packet else 2)
            or packet['total_seconds'] != RUN_SECONDS or packet['ci_seconds'] != 1800
            or packet['full_check_commands'] != json.loads(json.dumps(COMMANDS))
            or set(packet['pr_required_checks']) != set(CHECKS) or packet['integration_id'] != 15368
            or packet['main_ci'] != {'411235444': '.github/workflows/ci.yml', '420351990': '.github/workflows/java.yml'}):
        raise PilotStop('orbita_scope_changed')
    resume.recovery_packet(packet, run)
    return packet


def granted_packet(root, run):
    return checked_packet(root, run, authorized=True)


def selection_profile(packet):
    return dict(repo=packet['repository'], base='main', version=2, order='number_ascending',
                trusted_user_ids=[packet['owner']], required_skills=[], required_mcp=[])


def guarded_github(token, guard):
    def request(method, path, payload=None):
        guard()
        return cycle_closeout_https._request(token, method, path, payload)
    return request


def preview_selection(root, run, token_path):
    packet = checked_packet(root, run, authorized=False)
    token = token_path.read_text().strip()
    def guard():
        if checked_packet(root, run, authorized=False) != packet:
            raise PilotStop('orbita_scope_changed')
    request = guarded_github(token, guard)
    cycle_closeout_https.verify_token_owner(token, packet['owner'], transport=request)
    source = OperatorGitHub(request, packet['owner'])
    repo = request('GET', source.repo)
    if repo['id'] != packet['repository_id'] or repo['full_name'] != packet['repository']:
        raise PilotStop('packet_repository_changed')
    number = packet['issue_number']
    target = PacketIssue(number, packet['issue_node_id'], packet['body_digest'])
    status = 'selected'
    if packet.get('issue_claimed'):
        resume.verify_marker(target, source.read, selection_profile(packet), packet['owner'], run)
        status = 'verified_only'
    else:
        target.read(source.read, selection_profile(packet), packet['owner'])
    guard()
    return dict(status=status, repository=packet['repository'], number=number,
                issue_node_id=packet['issue_node_id'], packet=fingerprint(packet), authorized=False)


class Candidate:
    """Only the two permitted UTF-8 documents are writable, in one SQLite transaction."""
    def __init__(self, base, modes, recovery, run, parent_date):
        self.base, self.modes = base, modes
        self.recovery, self.run = recovery, run
        self.key = 'operator-edits:' + run
        self.parent_date = parent_date

    def files(self):
        edits = self.recovery.progress(self.key)
        return dict(self.base) if edits is None else self.base | PROFILE.edits(canonical(edits).encode())

    def snapshot(self):
        tree = tree_id(self.files(), self.modes)
        head = PROFILE.revision
        if tree != PROFILE.project_tree:
            payload = draft_commit(head, tree, self.run, self.parent_date)
            author = payload['author']
            timestamp = int(datetime.fromisoformat(author['date']).timestamp())
            actor = f"{author['name']} <{author['email']}> {timestamp} +0000"
            commit = (f"tree {tree}\nparent {head}\nauthor {actor}\ncommitter {actor}\n\n"
                      f"{payload['message']}\n").encode()
            head = sha1(b'commit %d\0' % len(commit) + commit).hexdigest()
        return dict(tree=tree, head=head)

    def tools(self):
        from langchain_core.tools import tool

        @tool
        def read_candidate() -> str:
            """Read the two authorized files for this Issue and their current tree."""
            files = self.files()
            return canonical(dict(**self.snapshot(), files={p: files[p].decode() for p in PATHS}))

        @tool
        def write_candidate(watcher: str, verification_tests: str) -> str:
            """Replace tools/watch_ci.py and tests/test_verification_tools.py together."""
            edits = dict(zip(PATHS, (watcher, verification_tests), strict=True))
            PROFILE.edits(canonical(edits).encode())
            self.recovery.progress(self.key, edits)
            return canonical(self.snapshot())
        return [read_candidate, write_candidate]


def worker_config(bundle):
    from deerflow.config.app_config import AppConfig
    from tools.orbita_project import pilot_codex_config

    config = AppConfig.model_validate(dict(models=[pilot_codex_config()], llm_call=dict(retry_max_attempts=1),
        skills=dict(path=str(bundle / 'skills'), container_path='/bundle/skills'),
        sandbox=dict(use='deerflow.sandbox.local:LocalSandboxProvider')))
    # The tool reads only the two bounded pilot files. Skill resources cannot
    # resolve the external artifact that a budgeted tool result would reference.
    config.tool_output.exempt_tools.append('read_candidate')
    return config


def run_worker(root, state, run, packet, exchange):
    from tools.deerflow_engineering import NativeEngineeringRole
    from tools.orbita_project import assemble_orbita
    from setupaiv2_deerflow.auth import AuthStopped, inspect_auth
    if Path('/var/run/docker.sock').exists():
        raise PilotStop('worker_has_daemon_access')
    recovery = Recovery(state / 'window.sqlite')
    window = PilotWindow.for_controller(recovery, run)
    bundle = Path('/bundle')
    if bundle_digest(bundle) != packet['skills_bundle']:
        raise PilotStop('skill_admission_revoked')
    base, modes = load_bundle(root / 'base.json', PROFILE.project_tree)
    body = (root / 'issue.md').read_bytes().decode('utf-8')
    if fingerprint(body) != packet['body_digest']:
        raise PilotStop('orbita_identity_changed')
    def permission(*_):
        return require_current(root, run, packet)
    permission()
    try:
        asyncio.run(inspect_auth(recover=False))
    except (AuthStopped, OSError, TimeoutError):
        raise PilotStop('codex_auth_not_ready') from None
    token = GITHUB_TOKEN_PATH.read_text().strip()
    def guard():
        permission()
        window.remaining()
    request = guarded_github(token, guard)
    if 'owner_tree' in packet:
        from tools.orbita_owner_window import interrupt_publication_response
        request = interrupt_publication_response(request)
    source = OperatorGitHub(request, packet['owner'])
    parent = request('GET', source.repo + '/git/commits/' + PROFILE.revision)
    if parent['sha'] != PROFILE.revision or parent['tree']['sha'] != PROFILE.project_tree:
        raise PilotStop('baseline_tree_changed')
    candidate = Candidate(base, modes, recovery, run, parent['committer']['date'])
    owner_patch = None
    if 'owner_tree' in packet:
        from tools.orbita_owner_window import owner_artifact
        candidate.key = 'owner-edits:' + run
        if candidate.snapshot()['tree'] != packet['owner_tree']:
            raise PilotStop('candidate_changed')
        owner_patch = owner_artifact(recovery, packet['owner_tree'])
    config = worker_config(bundle)
    role = NativeEngineeringRole(bundle, bundle / 'profiles/activation.json', config)
    selection = selection_profile(packet)
    policy = dict(merge=True, budget=1, required_checks=list(CHECKS))
    goal = dict(repository=PROFILE.repo, issue_number=packet['issue_number'], revision=PROFILE.revision, goal='Correct Orbita CI watcher',
        criteria=packet['criteria'], constraints=['Only edit the two approved paths. Checks: regression, build, full.'],
        decisions=[])

    def evidence(sha):
        progress = recovery.progress('profile:' + run)
        expected = progress['expected']
        commit = request('GET', source.repo + '/git/commits/' + sha)
        if (commit['sha'] != sha or commit['tree']['sha'] != expected['tree']
                or expected['goal'] != fingerprint(goal) or fingerprint(body) != packet['body_digest']):
            raise PilotStop('criteria_evidence_unconfirmed')
        if expected['tree'] != CI_WATCHER_TREE:
            check = progress['engineering']['checks'][-1]
            if (candidate.snapshot() != {k: expected[k] for k in ('head', 'tree')}
                    or check['status'] != 'success' or check['tree'] != expected['tree'] or check['head'] != expected['head']
                    or not PROFILE.changed_candidate_evidence(check['evidence'], expected['tree'], base,
                                                              candidate.files(), modes)):
                raise PilotStop('criteria_evidence_unconfirmed')
        urls = [f'https://github.com/{PROFILE.repo}/blob/{sha}/{p}' for p in PATHS]
        return {criterion: dict(met=True, sha=sha, urls=urls, remainder='') for criterion in goal['criteria']}

    project = assemble_orbita(profile=PROFILE, selection=selection, policy=policy, owner=packet['owner'],
        goal=goal, identity={k: packet[k] for k in ('repository_id','issue_node_id')}, issue_body=body, checked=[],
        token=token, journal=state / 'draft.sqlite', baseline=base, file_modes=modes, role=role,
        tools=candidate.tools(), files=candidate.files, snapshot=candidate.snapshot, check_broker=exchange,
        review=None, remote=None, owner_patch=owner_patch, workflows={int(k):v for k,v in packet['main_ci'].items()},
        ci_request=lambda path: request('GET', path), evidence=evidence, permission=permission, github_request=request)
    claims, execution = state / 'claims', state / 'execution'
    for directory in (claims, execution):
        directory.mkdir(exist_ok=True)
    post = source.claim
    if packet.get('issue_claimed'):
        resume.check_journal(state, packet['owner'], run)
        target = PacketIssue(packet['issue_number'], packet['issue_node_id'], packet['body_digest'])
        second_budget = packet.get('implementation_budget') == 2
        receipt_key = 'budget-2-worker:' if second_budget else 'plan-recovery:'
        if owner_patch is not None:
            receipt_key = 'budget-2:profile:'
        if recovery.progress(receipt_key + run) is None:
            resume.verify_marker(target, source.read, selection, packet['owner'], run)
        permission()
        if owner_patch is not None:
            from tools.orbita_owner_window import resume_owner_window
            resume_owner_window(recovery, packet, project.approval, window)
        else:
            transition = resume.resume_second_budget if second_budget else resume.resume_plan
            transition(recovery, run, packet, project.approval, window)
        post = resume.no_claim
    cycle = ProfileCycle(recovery, 'orbita', selection, revision=PROFILE.revision, policy=policy,
        owner=packet['owner'], github=source.read, post=post, claim_state=claims, execution_state=execution,
        project=project)
    task = dict(ready=True, repository=packet['repository'], issue_number=packet['issue_number'], run_id=run)
    while True:
        result = cycle.run(run, task=task)
        if result['next_action'] not in ('wait_review', 'wait_main_ci'):
            break
        permission()
        time.sleep(min(15, window.remaining()))
    return {k:result[k] for k in ('next_action','stop_reason','owner_notice') if k in result}


def main(argv=None, *, protocol=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['queue-packet']:
        from tools import orbita_operator_packet
        return orbita_operator_packet.main(argv[1:])
    if argv[:1] == ['queue-offline']:
        from tools import orbita_operator_queue
        return orbita_operator_queue.main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('preflight', 'launch', 'worker', 'broker'))
    parser.add_argument('--root', type=Path, default=Path('/operator'))
    parser.add_argument('--state', type=Path, default=Path('/state'))
    parser.add_argument('--run', required=True)
    parser.add_argument('--github-token-file', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == 'preflight':
            result = preview_selection(args.root, args.run, args.github_token_file or GITHUB_TOKEN_PATH)
            print(canonical(result), flush=True)
            return 0
        packet = granted_packet(args.root, args.run)
        if args.mode == 'launch':
            from tools.orbita_operator_launch import launch
            return launch(args, packet)
        if os.environ.get('SETUPAIV2_OPERATOR_PACKET') != fingerprint(packet):
            raise PilotStop('operator_launch_changed')
        if args.mode == 'worker':
            def exchange(tree, edits, *, deadline):
                request = dict(run=args.run, tree=tree, edits=edits, deadline=asdict(deadline))
                print(canonical(request), file=protocol, flush=True)
                reply = message()
                if reply['binding'] != fingerprint(request):
                    raise PilotStop('broker_reply_changed')
                if reply.get('stop_reason') == 'candidate_requires_it_review':
                    raise PilotStop('candidate_requires_it_review')
                return reply['reports']
            result = run_worker(args.root, args.state, args.run, packet, exchange)
            print(canonical(dict(done=True, run=args.run)), file=protocol, flush=True)
            print(canonical(result), file=sys.stderr, flush=True)
            return int(result.get('next_action') != 'closeout_confirmed')

        base, modes = load_bundle(args.root / 'base.json', PROFILE.project_tree)
        def cancel(signum, frame):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            raise PilotStop('worker_disconnected')
        signal.signal(signal.SIGTERM, cancel)
        expires = time.clock_gettime(time.CLOCK_BOOTTIME) + RUN_SECONDS
        original = None
        with os.fdopen(os.dup(1), 'w', encoding='utf-8') as replies:
            os.dup2(2, 1)
            for index in range(5):  # Initial RED, three attempts and terminal notification.
                req = broker_request(sys.stdin.buffer, expires)
                if granted_packet(args.root, args.run) != packet:
                    raise PilotStop('orbita_scope_changed')
                if req == dict(done=True, run=args.run):
                    return 0
                if index == 4:
                    raise PilotStop('repair_budget_exhausted')
                if (set(req) != {'run','tree','edits','deadline'} or req['run'] != args.run
                        or not re.fullmatch('[a-f0-9]{40}',req['tree'])):
                    raise PilotStop('broker_request_changed')
                if 'owner_tree' in packet and (index != 0 or req['tree'] != packet['owner_tree'] or req['edits'] is None):
                    raise PilotStop('broker_request_changed')
                deadline = RunnerDeadline(**req['deadline'])
                if deadline.timeout(RUN_SECONDS+1) > RUN_SECONDS or original not in (None, deadline):
                    raise PilotStop('pilot_clock_unconfirmed')
                original = deadline
                expires = min(expires, deadline.expires)
                reply = dict(binding=fingerprint(req))
                try:
                    reply['reports'] = broker_checks(PROFILE, base, modes, req['tree'], req['edits'], deadline=deadline)
                except PilotStop as exc:
                    if str(exc) != 'candidate_requires_it_review':
                        raise
                    reply['stop_reason'] = str(exc)
                print(canonical(reply), file=replies, flush=True)
    except ForeignComment as exc:
        print(canonical(dict(next_action='stop', stop_reason='foreign_issue_comment', comment_id=exc.comment_id)))
        return 1
    except (PilotStop, Diagnostic, OSError, KeyError, ValueError, TypeError) as exc:
        reason = str(exc) if isinstance(exc, (PilotStop, Diagnostic)) else 'operator_input_or_transport_unconfirmed'
        print(canonical(dict(next_action='stop', stop_reason=reason)), flush=True)
        return 1


if __name__ == '__main__':
    if sys.argv[1:2] == ['worker']:
        with os.fdopen(os.dup(1), 'w', encoding='utf-8') as requests:
            os.dup2(2, 1)
            raise SystemExit(main(protocol=requests))
    raise SystemExit(main())
