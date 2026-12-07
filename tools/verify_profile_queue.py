"""Two fixture Issues and a separate profile through the same native controller."""
import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from urllib.parse import parse_qs, urlsplit

from tools.cycle_recovery import Recovery, completion_ready, fingerprint
from tools.verify_deerflow_resume import require
from tools.verify_profile_cycle import persistent_remote, core_fingerprint, read_fixture_journal


class QueueRemote:
    conditional_writes = True

    def __init__(self, remotes):
        self.remotes = remotes

    def current_main(self):
        from tools.orbita_operator_queue import REVISION
        merged = [remote for remote in self.remotes.values() if remote.merged]
        return merged[-1].merge_sha if merged else REVISION

    def issue_row(self, number):
        item = self.remotes[number]
        path = f"repos/{item.issue['repository']}/issues/{number}"
        row = item.github(['--method', 'GET', path])
        blockers = self.blockers(number)
        row['issue_dependencies_summary'] = dict(total_blocked_by=len(blockers),
            blocked_by=sum(b['state'] == 'open' for b in blockers))
        return row

    def blockers(self, number):
        return [self.remotes[20].issue] if number == 21 else []

    def github(self, args):
        path = args[-1]
        if args[0] == 'graphql' or re.fullmatch(r'repos/[^/]+/[^/]+', path):
            return next(iter(self.remotes.values())).github(args)
        if '/issues?' in path:
            return [[self.issue_row(n) for n, item in self.remotes.items() if item.issue['state'] == 'open']]
        match = re.search(r'/issues/([1-9][0-9]*)', path)
        require(match is not None, 'unexpected fixture route')
        number = int(match[1])
        if path.endswith(f'/issues/{number}'):
            return self.issue_row(number)
        if '/dependencies/blocked_by?' in path:
            return [self.blockers(number)]
        return self.remotes[number].github(args)

    def post(self, repo, number, body):
        return self.remotes[number].post(repo, number, body)

    def branch_remote(self, branch):
        return self.remotes[int(re.fullmatch(r'setupai/([1-9][0-9]*)-[a-f0-9]{32}', branch)[1])]

    def ref(self, repo, branch):
        return self.current_main() if branch == 'main' else self.branch_remote(branch).ref(repo, branch)

    def prepare(self, claim, *args, **kwargs):
        return self.remotes[claim['number']].prepare(claim, *args, **kwargs)

    def commit(self, repo, head):
        remote = next(remote for remote in self.remotes.values() if remote.head == head)
        return remote.commit(repo, head)

    def create_ref(self, repo, branch, head):
        return self.branch_remote(branch).create_ref(repo, branch, head)

    def drafts(self, repo, branch):
        return self.branch_remote(branch).drafts(repo, branch)

    def create_draft(self, repo, branch, *args, **kwargs):
        return self.branch_remote(branch).create_draft(repo, branch, *args, **kwargs)

    def review(self, expected):
        remote = self.remotes[expected['issue_number']]
        require(expected['head'] == remote.head, 'fixture review head mismatch')
        return remote.review(expected)

    def observe(self, expected):
        if isinstance(expected, str):
            receipts = [remote.observe(expected) for remote in self.remotes.values()]
            return next((receipt for receipt in receipts if receipt is not None), None)
        return self.remotes[expected['issue_number']].observe(expected)

    def merge(self, expected):
        return self.remotes[expected['issue_number']].merge(expected)

    def read(self, goal):
        return self.remotes[goal['issue_number']].read(goal) | dict(main_sha=self.current_main())

    def find(self, operation):
        return next((receipt for remote in self.remotes.values()
                     if (receipt := remote.find(operation)) is not None), None)

    def report_comments(self, goal):
        return self.remotes[goal['issue_number']].report_comments(goal)

    def apply(self, kind, operation, binding, expected, payload):
        remote = self.remotes[expected['issue_number']]
        remote.issue['main_sha'] = self.current_main()
        return remote.apply(kind, operation, binding, expected, payload)

    def deliver(self, operation, task):
        previous = self.remotes[task['issue_number'] - 1]
        return previous.deliver(operation, task)

    def ci(self, path):
        if '?' in path:
            sha = parse_qs(urlsplit(path).query)['head_sha'][0]
            remote = next((r for r in self.remotes.values() if r.merged and r.merge_sha == sha), None)
            return remote.ci(path) if remote else dict(total_count=0, workflow_runs=[])
        return self.remotes[int(path.rsplit('/', 1)[1])].ci(path)


def orbita_scope_digests(packet):
    require(packet['repository'] == 'prmAim/orbita'
            and packet['snapshot_main'] == '7ef9a6d82f6c9be33dbe42a6dc0b113ef2e521b9'
            and packet['authorized'] is False and packet['allow_partial_handoff'] is False,
            'unexpected offline scope packet')
    require([scope['issue'] for scope in packet['profiles']] == [20, 21],
            'expected one scope per issue in queue order')
    return {scope['issue']: fingerprint([packet['repository'], packet['snapshot_main'], scope])
            for scope in packet['profiles']}


def report_evidence(recovery, repository, run):
    """A finished worker is read back, never restarted just to recover its stdout."""
    saved = recovery.progress('profile:' + run) or {}
    completion = recovery.progress(run) or {}
    handoff = recovery.handoff(run)
    require(completion_ready(completion) and completion['closeout']['complete']
            and saved.get('completion', completion) == completion
            and saved.get('expected') == completion['binding']['expected']
            and completion['binding']['expected']['repository'] == repository
            and completion.get('next_action') in ('dispatched', 'no_work')
            and handoff == dict(task=completion.get('task')),
            'queue report completion unconfirmed')
    return fingerprint([saved, completion, handoff])


def read_report(recovery, repository, run, packet):
    if packet:
        from tools.orbita_pilot_worker import PilotStop
        stopped = recovery.progress('queue-window:' + packet['tasks'][0]['run'] + ':stop')
        if stopped is not None:
            raise PilotStop(stopped['reason'])
    record = recovery.progress('queue-report:' + run)
    if record is None:
        completion = recovery.progress(run) or {}
        if completion.get('next_action') not in ('dispatched', 'no_work'):
            return None
        evidence = report_evidence(recovery, repository, run)
        saved = recovery.progress('profile:' + run)
        expected_budget = (dict(packet=fingerprint(packet), repository=repository,
            runs=[packet['tasks'][0]['run'], fingerprint([packet['tasks'][0]['run'], repository, 21])[:32]])
            if packet else None)
        require(saved['binding'].get('queue_budget') == expected_budget,
                'queue report packet changed')
        counts, completed = {}, 0
        for number in ((20, 21) if repository == 'fixture/orbita' else (1,)):
            path = Path(recovery.path).parent / f'issue-{number}.sqlite'
            require(path.is_file(), 'queue report remote missing')
            remote, requests = read_fixture_journal(path)
            effects = dict(Counter(remote.get('effects', [])))
            require(requests == effects and all(n == 1 for n in effects.values()), 'duplicate queue effects')
            counts[str(number)] = dict(requests=requests, effects=effects)
            completed += remote.get('issue', {}).get('state') == 'closed'
        report = dict(status='passed', next_action=completion['next_action'], task=completion.get('task'),
            completed=completed, counts=counts, constraints=saved['goal']['constraints'],
            claim_profile=saved.get('claim_profile'), execution_packet=fingerprint(packet) if packet else None,
            budget=(dict(binding=expected_budget, task=recovery.progress('orbita-window:' + run),
                         ci=recovery.progress('orbita-window:' + run + ':ci')) if packet else None),
            core=core_fingerprint(), base=saved['binding']['revision'], merge=completion['merge_commit'])
        record = recovery.initial_progress('queue-report:' + run,
            dict(binding=fingerprint([repository, run, packet]), evidence=evidence, report=report))
    require(record['binding'] == fingerprint([repository, run, packet])
            and record['evidence'] == report_evidence(recovery, repository, run),
            'queue report binding changed')
    completion = recovery.progress(run)
    require(record['report']['task'] == completion.get('task')
            and record['report']['next_action'] == completion['next_action']
            and record['report']['merge'] == completion['merge_commit'], 'queue report handoff changed')
    return record['report']


def worker(root, repository, run, task=None, packet_path=None):
    from test_profile_cycle import fixture_cycle
    from tools.cycle_ci import MainCI

    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob('assembly-*'):
        require(old.resolve().is_relative_to(root) and old.is_dir(), 'unsafe fixture workspace')
        shutil.rmtree(old)
    assembly = root / ('assembly-' + uuid.uuid4().hex)
    assembly.mkdir()
    cycle, fixture, _ = fixture_cycle(assembly, audit_path=root / f'audit-{run}.jsonl')
    fixture.profile = replace(fixture.profile, repo=repository)
    remotes = {number: persistent_remote(fixture, root / f'issue-{number}.sqlite', 'none', number=number,
        merge_sha=fingerprint([repository, number, 'merge'])[:40],
        head=fingerprint([repository, number, 'head'])[:40])
        for number in ((20, 21) if repository == 'fixture/orbita' else (1,))}
    remote = QueueRemote(remotes)
    pin = root / f'base-{run}.json'
    if not pin.exists():
        with pin.open('x') as stream:
            json.dump(remote.current_main(), stream)
    fixture.profile = replace(fixture.profile, revision=json.loads(pin.read_text()))
    cycle.revision = fixture.profile.revision
    cycle.profile = cycle.profile | dict(repo=repository)
    cycle.name = repository.split('/')[1]
    cycle.recovery = Recovery(root / 'controller.sqlite')
    for name in ('claims', 'execution'):
        (root / name).mkdir(exist_ok=True)
    cycle.claim_state, cycle.execution_state = root / 'claims', root / 'execution'
    cycle.github, cycle.post = remote.github, remote.post
    scopes = {}
    execution_packet = None
    if repository == 'fixture/orbita':
        packet = json.loads(Path(__file__).with_name('verify_profile_queue_scopes.json').read_text())
        scopes = orbita_scope_digests(packet)
        if packet_path:
            from tools.orbita_operator_packet import read_packet
            execution_packet = read_packet(packet_path)
            require([t['profile'] for t in execution_packet['tasks']] == packet['profiles'],
                    'execution packet scopes changed')
    if 21 in remotes and remotes[21].issue['state'] == 'open' and not remotes[21].comments:
        from tools.select_issue import ineligibility
        reason = ineligibility(remote.github, repository, remote.issue_row(21),
                               set(cycle.profile['trusted_user_ids']))
        require(reason == ('issue_blocked' if remotes[20].issue['state'] == 'open' else None),
                'dependent issue eligibility does not match the first closeout')
    project = cycle.project
    project.workspace = assembly / 'work'
    shutil.rmtree(project.workspace)
    project.draft = replace(project.draft, profile=fixture.profile, publisher=remote, journal=root / 'draft.sqlite')
    project.goal = lambda claim: dict(repository=repository, issue_number=claim['number'], revision='criteria-v1',
        goal='Fix addition', criteria=['addition'], decisions=['approved seam'],
        constraints=['offline'] + ([scopes[claim['number']]] if scopes else [])
            + ([fingerprint(execution_packet)] if execution_packet else []))
    project.review, project.remote = remote.review, remote
    project.issue_remote, project.receiver = remote, remote
    project.ci = MainCI(repository, {10: '.github/workflows/ci.yml'}, remote.ci)
    if scopes:
        from tools.orbita_operator_queue import claim_profile
        project.claim_profile = lambda claim: claim_profile(cycle.recovery, claim,
            repository=repository, revision=fixture.profile.revision, tree=fixture.profile.project_tree,
            predecessor=(execution_packet['tasks'][0]['run'] if execution_packet
                else fingerprint([repository, 'first'])[:32]) if claim['number'] == 21 else None)
    if execution_packet:
        from tools.orbita_queue_window import QueueWindow
        project.queue_window = QueueWindow(cycle.recovery, execution_packet, run, repository=repository)
        check = project.check
        def budgeted_check(*, deadline):
            deadline.timeout(120)
            result = check()
            deadline.timeout(120)
            return result
        project.check = budgeted_check

    from tools.verify_profile_cycle import invoke_native
    result = invoke_native(cycle, fixture, root, run, dict(task=task))['cycle']
    require(result['next_action'] in ('dispatched', 'no_work'), str(result))
    print(json.dumps(read_report(cycle.recovery, repository, run, execution_packet)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--repository')
    parser.add_argument('--run')
    parser.add_argument('--task')
    parser.add_argument('--packet', type=Path)
    args = parser.parse_args(argv)
    execution_packet = None
    if args.packet:
        from tools.orbita_operator_packet import read_packet
        execution_packet = read_packet(args.packet)
    if args.worker:
        worker(args.root, args.repository, args.run, json.loads(args.task) if args.task else None, args.packet)
        return
    reports, completed, dispatches = [], {}, 0
    for repository in ('fixture/orbita', 'fixture/fortune'):
        root = args.root / repository.split('/')[1]
        run = fingerprint([repository, 'first'])[:32]
        if execution_packet and repository == 'fixture/orbita':
            run = execution_packet['tasks'][0]['run']
        previous_merge = None
        task = None
        for _ in range(3):
            root.mkdir(parents=True, exist_ok=True)
            recovery = Recovery(root / 'controller.sqlite')
            packet = execution_packet if repository == 'fixture/orbita' else None
            report = read_report(recovery, repository, run, packet)
            command = [sys.executable, '-B', '-m', 'tools.verify_profile_queue', '--worker',
                '--root', str(root), '--repository', repository, '--run', run,
                *(['--packet', str(args.packet.resolve())] if args.packet else []),
                *(['--task', json.dumps(task)] if task else [])]
            if report is not None:
                # Completed predecessor windows may have expired. Their confirmed
                # reports preserve the handoff without consuming a new task window.
                pass
            elif execution_packet and repository == 'fixture/orbita':
                from tools.orbita_queue_window import QueueWindow
                window = QueueWindow(recovery, execution_packet, run,
                                     repository=repository)
                process = window.supervise(command)
            else:
                process = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if report is None:
                require(process.returncode == 0, process.stderr[-3000:] + process.stdout[-1000:])
                report = read_report(recovery, repository, run, packet)
                require(report is not None and json.loads(process.stdout) == report,
                        'queue worker report unconfirmed')
            require(not reports or reports[0]['core'] == report['core'], 'core changed between profiles')
            if previous_merge is not None:
                require(report['base'] == previous_merge, 'next Issue did not start from merged main')
            reports.append(dict(repository=repository, **report))
            completed[repository] = report['completed']
            if report['next_action'] == 'no_work':
                break
            dispatches += 1
            task = report['task']
            require(task['repository'] == repository, 'cross-profile task')
            run, previous_merge = task['run_id'], report['merge']
        else:
            raise AssertionError('fixture queue did not stop')
    require(completed == {'fixture/orbita': 2, 'fixture/fortune': 1} and dispatches == 1, 'queue incomplete')
    print(json.dumps(dict(status='passed', completed=completed, dispatches=dispatches, reports=reports, live_calls=0)))


if __name__ == '__main__':
    main()
