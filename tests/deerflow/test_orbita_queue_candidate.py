"""Queue composition with native roles and synthetic external transports."""
from dataclasses import replace
from hashlib import sha256
import json
import pytest

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from test_profile_cycle import fixture_cycle
from test_engineering_pass import PR_BODY
from tools import orbita_operator_packet as packets
from tools import orbita_operator_queue as queue
from tools.cycle_recovery import fingerprint
from tools.orbita_operator_it_policy import candidate_binding, clock_now
from tools.project_gate import tree_id
from tools.verify_orbita_postgres import IMAGES


def candidate_fixture(root, monkeypatch, *, grant_candidate=False, packet_input=None, assembly=None, complete=False,
                      no_changes=False, handoff=False, continuation=None, state_root=None, source_files=None,
                      remote_factory=None):
    from tools.orbita_operator_adapters import assemble_queue_candidate
    cycle, fixture, remote = fixture_cycle(assembly or root)
    base = {p: b'class Fixture {}\n' for scope in queue.profiles() for p in scope['writable_files']}
    base['backend/pom.xml'] = b'<project>fixture dependencies</project>\n'
    if source_files is not None:
        base = dict(source_files)
    modes = dict.fromkeys(base, '100644')
    if continuation is None:
        monkeypatch.setattr(packets, 'TREE', tree_id(base, modes))
    monkeypatch.setattr(packets, 'OWNER', 123)
    monkeypatch.setattr(packets, 'ISSUES', {n: (f'issue-{n}', sha256(b'').hexdigest()) for n in (20, 21)})
    packet = packets.packet_for(
        packet_input['operator_commit'] if packet_input else 'a' * 40,
        packet_input['runtime_image'] if packet_input else 'sha256:' + 'b' * 64,
        packet_input['tasks'][0]['run'] if packet_input else '1' * 32,
        packet_input['engine_images'] if packet_input else dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    number, revision = 20, packet['initial_revision']
    if continuation is not None:
        number, revision, base, modes, remote, queue_remote = continuation
    if remote_factory is not None and continuation is None:
        remote = remote_factory(fixture, number=20)
    fixture.profile = replace(fixture.profile, repo=packet['repository'], revision=revision)
    remote.fixture = fixture
    if assembly is not None and continuation is None:
        from tools.verify_profile_cycle import persistent_remote
        remote = persistent_remote(fixture, root / 'remote.sqlite', 'none', number=20)
    remote.issue.update(repository=packet['repository'], issue_number=number)
    task = packets.task_for(packet, number)
    path = task['profile']['writable_files'][0]
    dependency = next(p for p in base if p not in task['profile']['writable_files'])
    edited = base | {path: b'class Changed {}\n'}
    goal = dict(repository=packet['repository'], issue_number=number, revision=revision,
                goal='Fixture candidate', criteria=['fixture requirement'], constraints=['offline'], decisions=[])
    if complete:
        from tools.orbita_queue_evidence import matrix
        goal['criteria'] = [row['criterion'] for row in matrix(number)]
    observed, runs = [], []

    def github(args):
        if continuation is not None:
            return queue_remote.github(args)
        route = args[-1]
        if route == 'repos/' + packet['repository']:
            return dict(id=packet['repository_id'], full_name=packet['repository'])
        if route.endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=packet['initial_revision']))
        if route.endswith('/git/commits/' + packet['initial_revision']):
            return dict(sha=packet['initial_revision'], tree=dict(sha=packet['initial_tree']))
        return remote.github(args)

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'fixture-queue-candidate'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            assert not no_changes, 'Already satisfied fixture must not execute engineering roles'
            text = '\n'.join(str(m.content) for m in messages)
            phase = next(p for p in ('plan', 'implement', 'review-standards', 'review-spec', 'pr')
                         if f'"phase":"{p}"' in text)
            outputs = [m for m in messages if m.type == 'tool']
            if phase == 'implement' and not outputs:
                reply = AIMessage(content='', tool_calls=[dict(name='read_candidate', args={'paths': [dependency]}, id='read')])
            elif phase == 'implement' and outputs[-1].name == 'read_candidate':
                observed.append(json.loads(outputs[-1].content))
                reply = AIMessage(content='', tool_calls=[dict(name='write_candidate', args={'edits': {path: edited[path].decode()}}, id='write')])
            else:
                answer = {'plan': {c: ['targeted', 'full'] for c in goal['criteria']}} if phase == 'plan' else (
                    dict(approved=True, head=project.snapshot()['head'], findings=[]) if phase.startswith('review') else dict(body=PR_BODY))
                reply = AIMessage(content=json.dumps(answer))
            return ChatResult(generations=[ChatGeneration(message=reply)])

    monkeypatch.setattr('deerflow.subagents.executor.create_chat_model', lambda *a, **k: Model())

    def runner(files, modes, commands, *, deadline, admission):
        tree = tree_id(files, modes)
        admission.check(tree, commands, packet['runner_image'])
        runs.append(tree)
        rows = [dict(kind='failsafe-reports' if p.endswith('IT.java') else 'surefire-reports',
            name='TEST-' + p.removeprefix('backend/src/test/java/').removesuffix('.java').replace('/', '.') + '.xml',
            tests=1, failures=0, errors=0, skipped=0) for p in files
            if p.startswith('backend/src/test/java/') and p.endswith(('Test.java', 'IT.java'))]
        red = files == base
        if red:
            rows[0]['failures'] = 1
        directory, argv = commands[0]
        return dict(status='failed' if red else 'passed', tree=tree, image=packet['runner_image'],
            tracked_inputs_unchanged=True, network='orbita-it-' + 'a' * 32, container='c' * 64,
            stages=[dict(directory=directory, command=list(argv), exit=int(red), missing_classes=[], test_reports=rows)])

    extra = {}
    if complete:
        from tools.orbita_operator_adapters import assemble_queue_completion
        from test_orbita_queue_completion import completion_ports
        assemble_queue_candidate = assemble_queue_completion
        extra = completion_ports(remote, packet, goal)
        if handoff:
            remote.followup = True
            extra['receiver'] = remote
            extra['permission'] = lambda phase, *_: True
        if no_changes:
            extra['no_changes'] = True
            remote.merge_sha = revision
            remote.issue['main_sha'] = revision
    cycle = assemble_queue_candidate(packet, state=(state_root or root) / 'queue', baseline=base, modes=modes,
        goal=goal, issue_body='', role=fixture.role, github=github, post=remote.post,
        runner=runner, parent_date='2026-12-07T00:00:00Z', **extra)
    project = cycle.project
    if complete:
        fixture.snapshot = project.snapshot
        remote.base_tree = tree_id(base, modes)
        remote.candidate_snapshot = project.snapshot
        remote.candidate_files = project.files
    claim = dict(repo=packet['repository'], number=number, owner=packet['owner'], run_id=task['run'], claim_id=42)
    bound = queue.claim_profile(cycle.recovery, claim, repository=packet['repository'],
                                revision=revision, tree=tree_id(base, modes), predecessor=task['predecessor'])
    clock, now = clock_now()
    now = int(now)  # Integer endpoints avoid rounding a 3600-second grant above its limit.
    for files in ([] if grant_candidate is None else [base, edited] if grant_candidate else [base]):
        context = candidate_binding(packet, bound, base, files, modes)
        digest = fingerprint(context)
        cycle.recovery.initial_progress('queue-it-grant:' + digest, dict(binding=digest, authorized=True,
            owner=packet['owner'], clock_id=clock, issued_at=now, expires_at=now + 3600))
        cycle.recovery.initial_progress('queue-it-review:' + digest, dict(binding=digest, approved=True, independent=True,
            reviewer_run='3' * 32, role='it-safety', skills_bundle=packet['skills_bundle'], findings=[], tests_preserved=True))
    return cycle, packet, observed, runs, remote, edited


def test_queue_candidate_reaches_broker_without_grant_and_never_publishes(tmp_path, monkeypatch):
    cycle, packet, observed, runs, remote, edited = candidate_fixture(tmp_path, monkeypatch)
    run = packet['tasks'][0]['run']
    result = cycle.run(run)
    assert result['stop_reason'] == 'queue_it_permission_missing'
    assert cycle.project.files() == edited
    assert observed[0]['requirements']['criteria'] == ['fixture requirement']
    assert remote.effects == ['claim']
    assert runs == [packet['initial_tree']]
    assert cycle.recovery.progress('profile:' + run)['claim_profile']['claim']['number'] == 20


def test_fixture_admission_prepares_exact_candidate_without_publication(tmp_path, monkeypatch):
    cycle, packet, observed, runs, remote, edited = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True)
    run = packet['tasks'][0]['run']
    result = cycle.run(run)
    assert result['next_action'] == 'candidate_prepared', result
    assert result['candidate'] == cycle.project.snapshot()
    assert cycle.project.files() == edited
    assert remote.effects == ['claim']
    assert len(runs) == 3
    assert runs[0] == packet['initial_tree']
    assert runs[1:] == [result['candidate']['tree']] * 2
    assert cycle.run(run) == result
    assert len(runs) == 3 and remote.effects == ['claim']


def test_candidate_rehearsal_command_survives_process_restart(tmp_path):
    import os
    import subprocess
    import sys
    packet = packets.packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                                dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    path = tmp_path / 'packet.json'
    path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    reports = []
    for _ in range(2):
        process = subprocess.run([sys.executable, '-B', '-m', 'tools.orbita_operator', 'queue-packet',
            'rehearse-candidate', '--packet', str(path), '--root', str(tmp_path / 'state')],
            capture_output=True, text=True, timeout=120,
            env=os.environ | dict(SETUPAIV2_QUEUE_OPERATOR_COMMIT=packet['operator_commit'],
                                  SETUPAIV2_QUEUE_RUNTIME_IMAGE=packet['runtime_image']))
        assert process.returncode == 0, process.stderr[-3000:] + process.stdout[-2000:]
        reports.append(json.loads(process.stdout))
    assert reports[0]['candidate'] == reports[1]['candidate']
    assert [r['synthetic_runner_calls'] for r in reports] == [3, 0]
    assert all(r['effects'] == ['claim'] and r['live_calls'] == 0 for r in reports)
    assert reports[0]['execution_packet'] == fingerprint(packet)


def test_adapter_rebinding_stops_durably_before_claim_or_model(tmp_path, monkeypatch):
    cycle, packet, observed, runs, remote, _ = candidate_fixture(tmp_path, monkeypatch)
    run = packet['tasks'][0]['run']
    original = cycle.project.packet['runtime_image']
    cycle.project.packet['runtime_image'] = 'sha256:' + 'e' * 64
    assert cycle.run(run)['stop_reason'] == 'queue_adapter_binding_changed'
    cycle.project.packet['runtime_image'] = original
    assert cycle.run(run)['stop_reason'] == 'queue_adapter_binding_changed'
    assert observed == runs == remote.effects == []


@pytest.mark.parametrize('changed', ['profile', 'base', 'requirements'])
def test_adapter_input_drift_stops_before_effects(tmp_path, monkeypatch, changed):
    cycle, packet, observed, runs, remote, _ = candidate_fixture(tmp_path, monkeypatch)
    if changed == 'profile':
        cycle.project.packet['tasks'][0]['profile']['writable_files'].append('new.txt')
    elif changed == 'base':
        cycle.project.baseline[next(iter(cycle.project.baseline))] = b'changed'
    else:
        cycle.project.target['criteria'].append('invented criterion')
    result = cycle.run(packet['tasks'][0]['run'])
    assert result['stop_reason'] == 'queue_adapter_binding_changed'
    assert observed == runs == remote.effects == []


def test_reconstructed_adapter_cannot_erase_rebinding_refusal(tmp_path, monkeypatch):
    from tools.orbita_operator_adapters import assemble_queue_candidate
    cycle, packet, _, runs, remote, _ = candidate_fixture(tmp_path, monkeypatch, grant_candidate=True)
    run = packet['tasks'][0]['run']
    assert cycle.run(run)['next_action'] == 'candidate_prepared'
    def rebuild(goal):
        return assemble_queue_candidate(packet, state=tmp_path / 'queue', baseline=cycle.project.baseline,
            modes=cycle.project.file_modes, goal=goal, issue_body='', role=cycle.project.role,
            github=cycle.github, post=cycle.post,
            runner=lambda *a, **k: pytest.fail('confirmed runner must not repeat'),
            parent_date='2026-12-07T00:00:00Z')
    changed = rebuild(cycle.project.target | dict(decisions=['changed after restart']))
    assert changed.run(run)['next_action'] == 'stop'
    original = rebuild(cycle.project.target)
    assert original.run(run)['next_action'] == 'stop'
    assert len(runs) == 3 and remote.effects == ['claim']
