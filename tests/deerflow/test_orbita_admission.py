"""One-Issue controller with synthetic provider, runner and GitHub transports."""
import json
from unittest.mock import Mock, patch

import pytest

from test_profile_cycle import fixture_cycle, RUN, MERGE
from tools.draft_orbita import OrbitaProfile, PATHS, REGRESSION
from tools.orbita_project import assemble_orbita
from tools.orbita_runner import COMMANDS
from tools.orbita_profile_check import ADDED_TEST_RED, CANDIDATE_REPRODUCTION, REPRODUCTION
from tools.project_gate import tree_id


@pytest.fixture(autouse=True)
def offline_account(monkeypatch):
    monkeypatch.setenv('SETUPAIV2_ORBITA_WORKER', '')
    def user_only(token, method, path, payload=None):
        assert (token, method, path, payload) == ('fixture', 'GET', 'user', None)
        return dict(type='User', id=123)
    with patch('tools.cycle_closeout_https._request', side_effect=user_only):
        yield


def runner_receipts(profile, tree, *, red_tree=None):
    def receipt(commands):
        stages = []
        for directory, argv in commands:
            reports = [dict(kind='surefire-reports', name='TEST-' + name + '.xml', tests=1,
                            failures=0, errors=0, skipped=0)
                       for arg in argv if arg.startswith('-Dtest=') for name in arg[7:].split(',')]
            stages.append(dict(directory=directory, command=list(argv), exit=0, missing_classes=[], test_reports=reports))
        return dict(status='passed', tree=tree, image=profile.image, container='f' * 64,
                    tracked_inputs_unchanged=True, network='none', stages=stages)
    full = receipt(COMMANDS)
    full['network'] = 'orbita-it-' + RUN
    full['stages'][-1]['test_reports'] = [
        dict(kind=kind, name='TEST-p.' + name + '.xml', tests=1, failures=0, errors=0, skipped=0)
        for kind, name in [('surefire-reports', 'Unit'), ('failsafe-reports', 'PilotIT')]]
    evidence = dict(regression=receipt(REGRESSION), build=receipt(COMMANDS[:-1]), full=full)
    if red_tree:
        evidence['candidate_reproduction'] = receipt(CANDIDATE_REPRODUCTION)
        evidence['added_test_red'] = receipt(ADDED_TEST_RED) | dict(tree=red_tree)
        full.update(tree=profile.project_tree, stages=full['stages'][-1:])
    return evidence


def pilot(root, *, merge=True, issue_number=1, alternative=False, recorded=None, **changes):
    cycle, fixture, remote = fixture_cycle(root, merge=merge)
    from tools.orbita_pilot_worker import PilotWindow
    import os
    window = PilotWindow(cycle.recovery, RUN)
    window.start()
    os.environ['SETUPAIV2_ORBITA_WORKER'] = window.worker
    base = dict.fromkeys(PATHS, b'old') | {'backend/src/test/java/p/PilotIT.java': b'class PilotIT {}'}
    if alternative:
        base[PATHS[1]] = b'class WatchCiTests(unittest.TestCase):\n    def test_old(self): pass\n'
    modes = dict.fromkeys(base, '100644')
    profile = OrbitaProfile(cycle.revision, tree_id(base, modes))
    candidate = base | dict.fromkeys(PATHS, b'new')
    criteria = ['addition']
    if alternative:
        candidate[PATHS[1]] = base[PATHS[1]] + b'    def test_rerun(self): assert watch() == 1\n'
    if recorded:
        from tools.verify_orbita_profile_check import PROFILE, probe_inputs
        base, candidate, modes = probe_inputs(recorded, alternative=True)
        cycle.revision = PROFILE.revision
        profile = PROFILE
        from tools.cycle_recovery import fingerprint
        from tools.orbita_operator import CRITERIA_DIGEST
        criteria = json.loads((recorded / 'snapshot.json').read_bytes())['criteria']
        assert fingerprint(criteria) == CRITERIA_DIGEST
    fixture.candidate = candidate
    from tools.deerflow_platform import codex_model_config
    from deerflow.config.app_config import AppConfig
    config = fixture.role.app_config.model_dump()
    config.update(models=[codex_model_config('gpt-5.4')], llm_call=dict(retry_max_attempts=1))
    fixture.role.app_config = AppConfig.model_validate(config)
    from langchain_core.tools import tool
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from test_engineering_pass import PR_BODY
    workspace = root / 'orbita'
    for path, data in base.items():
        target = workspace / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def files():
        return {path: (workspace / path).read_bytes() for path in base}

    def snapshot():
        tree = tree_id(files(), modes)
        return dict(head=profile.revision if files() == base else 'd' * 40, tree=tree)

    @tool
    def write_candidate() -> str:
        """Write the two approved synthetic edits."""
        for path in PATHS:
            (workspace / path).write_bytes(candidate[path])
        return 'updated'

    @tool
    def read_candidate() -> str:
        """Read the pinned candidate for review."""
        return json.dumps(snapshot())

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-orbita'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            text = '\n'.join(str(message.content) for message in messages)
            phase = next(p for p in ('plan', 'implement', 'review-standards', 'review-spec', 'review-published', 'pr')
                         if f'"phase":"{p}"' in text)
            fixture.seen.append(phase)
            if phase == 'implement' and not any(m.type == 'tool' for m in messages):
                reply = AIMessage(content='', tool_calls=[dict(name='write_candidate',
                    args=getattr(fixture, 'write_args', {}), id='edit')])
            else:
                answer = {'plan': {c: ['regression'] for c in criteria}} if phase == 'plan' else (
                    dict(approved=True, head=fixture.snapshot()['head']) if phase.startswith('review') else dict(body=PR_BODY))
                if phase == 'review-published':
                    assert all(path in text for path in PATHS)
                    answer = dict(approved=True, head=remote.head, findings=[])
                reply = AIMessage(content=json.dumps(answer))
            return ChatResult(generations=[ChatGeneration(message=reply)])

    fixture.model = Model()

    def check(*, deadline):
        assert 0 < deadline.timeout(3600) <= 3600
        status = 'failure' if files() == base else 'success'
        return snapshot() | dict(status=status, checks=['regression'],
                                 evidence=runner_receipts(profile, snapshot()['tree']))
    fixture.profile, fixture.snapshot = profile, snapshot
    remote.issue.update(repository=profile.repo, issue_number=issue_number, url=f'https://github.com/{profile.repo}/issues/{issue_number}')
    goal = cycle.project.goal(None) | dict(repository=profile.repo, issue_number=issue_number, criteria=criteria)
    remote.issue['criteria'] = criteria
    if issue_number == 64:
        cycle.policy['required_checks'] = ['checks', 'verify', 'scope / scope']
    cycle.profile = cycle.profile | dict(repo=profile.repo)
    def ci(path):
        row = remote.ci(path)
        if '?' in path:
            first = row['workflow_runs'][0]
        else:
            first = row
        second = first | dict(id=2, workflow_id=11, path='.github/workflows/java.yml',
                              html_url=f'https://github.com/{profile.repo}/actions/runs/2')
        if '?' in path:
            return dict(total_count=2, workflow_runs=[first, second])
        return second if path.endswith('/2') else first

    def github(args):
        if args[-1].endswith('/git/commits/' + profile.revision):
            return dict(sha=profile.revision, tree=dict(sha=profile.project_tree))
        if args[-1].endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=profile.revision))
        return remote.github(args)

    cycle.github = github
    options = dict(profile=profile, selection=cycle.profile, policy=cycle.policy, owner=cycle.owner,
        goal=goal, identity=dict(repository_id=7001, issue_node_id=f'issue-{issue_number}'), issue_body='', checked=[],
        token='fixture', journal=root / 'orbita.sqlite', baseline=base, file_modes=modes, role=fixture.role, workspace=workspace,
        tools=[read_candidate, write_candidate], files=files, snapshot=snapshot, check=check, review=remote.review, remote=remote,
        workflows={10: '.github/workflows/ci.yml', 11: '.github/workflows/java.yml'}, ci_request=ci, evidence=cycle.project.evidence,
        permission=lambda phase, approval, claim: True)
    if issue_number == 64:
        def broker(tree, edits, *, deadline):
            assert 0 < deadline.timeout(3600) <= 3600
            if edits is None:
                assert tree == profile.project_tree
                if recorded:
                    return {'reproduction': json.loads((recorded/'red.json').read_bytes())}
                directory, argv = REPRODUCTION[0]
                red = dict(status='failed', tree=tree, image=profile.image, container='1'*64,
                    tracked_inputs_unchanged=True, network='none', stages=[dict(directory=directory,
                    command=list(argv), exit=1, diagnostic='orbita64: stale success')])
                return {'reproduction': red}
            assert edits == json.loads(profile.pack(base, candidate, modes, tree))
            if recorded:
                return json.loads((recorded/'green.json').read_bytes())
            red_tree = tree_id(base | {PATHS[1]: candidate[PATHS[1]]}, modes) if alternative else None
            return runner_receipts(profile, tree, red_tree=red_tree)
        options.pop('check')
        options['check_broker'] = broker
    cycle.project = assemble_orbita(**(options | changes))
    return cycle, fixture, remote, dict(ready=True, repository=profile.repo, issue_number=issue_number, run_id=RUN)


@pytest.mark.parametrize('changes,number,reason', [
    ({'workflows': {10: '.github/workflows/ci.yml'}}, 1, 'orbita_ci_policy_changed'),
    ({'issue_body': 'changed'}, 1, 'orbita_identity_changed'),
    ({'goal': dict(repository='prmAim/orbita', issue_number=1, revision='v1', goal='test',
                   criteria=['addition', 'addition'], decisions=[], constraints=[])}, 1, 'orbita_dependency_missing'),
    ({'role': None}, 1, 'orbita_dependency_missing'),
    ({'tools': [None]}, 1, 'orbita_dependency_missing'),
    ({'check': lambda: None}, 1, 'orbita_dependency_missing'),
    ({'journal': None}, 1, 'orbita_dependency_missing'),
    ({'evidence': None}, 1, 'orbita_dependency_missing'),
    ({'permission': lambda phase, *_: phase != 'publish'}, 1, 'orbita_permission_missing'),
    ({}, 2, 'orbita_scope_changed'),
    ({'identity': dict(repository_id=7002, issue_node_id='issue-1')}, 1, 'orbita_identity_changed')])
def test_refusal_before_claim_and_model(tmp_path, changes, number, reason):
    cycle, fixture, remote, task = pilot(tmp_path, **changes)
    cycle.post = Mock(wraps=cycle.post)
    with patch('tools.draft_github.GitHubDrafts._request') as publisher:
        for _ in range(2):
            result = cycle.run(RUN, task=task | dict(issue_number=number))
            assert result['stop_reason'] == reason
            assert cycle.recovery.progress('profile:' + RUN) == result
        publisher.assert_not_called()
    cycle.post.assert_not_called()
    assert fixture.seen == remote.effects == []


def test_operator_adapter_admission_is_independent_of_pilot(tmp_path):
    """A pair adapter must enforce its own admission before claim or inference."""
    from dataclasses import fields
    from tools.operator_project import OperatorProject

    class DisabledPair(OperatorProject):
        def admit(self, cycle, task, claim):
            return 'queue_adapter_disabled'

    cycle, fixture, remote, task = pilot(tmp_path)
    cycle.project = DisabledPair(**{f.name: getattr(cycle.project, f.name)
                                   for f in fields(OperatorProject)})
    result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'queue_adapter_disabled'
    assert result['failure_stage'] == 'admission'
    assert cycle.recovery.progress('profile:' + RUN) == result
    assert remote.effects == fixture.seen == []


def test_revocation_after_claim_blocks_first_model(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path, permission=lambda phase, scope, claim: claim is None)
    result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'authorization_revoked'
    assert remote.effects == ['claim'] and fixture.seen == []
    assert cycle.run(RUN, task=task)['stop_reason'] == 'orbita_permission_missing'
    assert remote.effects == ['claim'] and fixture.seen == []


def test_packet_label_removed_after_claim_intent_prevents_post(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path, issue_number=64)
    read = cycle.github
    def mutate_after_intent(args):
        result = read(args)
        if args[-1].endswith('/issues/64') and any(cycle.claim_state.iterdir()):
            return result | dict(labels=[])
        return result
    cycle.github = mutate_after_intent
    result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'issue_not_ready'
    assert remote.effects == fixture.seen == []


def test_orbita64_broker_without_deadline_is_rejected_before_claim(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path, issue_number=64, check_broker=lambda tree, edits: {})
    result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'orbita_dependency_missing'
    assert remote.effects == [] and fixture.seen == []


@pytest.mark.parametrize('merge,number,external,operator', [
    (False, 1, False, False), (True, 1, False, False), (True, 64, False, False),
    (True, 64, True, False), (True, 64, False, True), (True, 64, False, 'alternative'),
    (True, 64, False, 'owner')])
def test_single_issue_pilot(tmp_path, merge, number, external, operator, monkeypatch):
    from pathlib import Path
    import os
    alternative = operator in ('alternative', 'owner')
    packet = os.getenv('ORBITA_OFFLINE_RECEIPTS') if alternative else None
    cycle, fixture, remote, task = pilot(tmp_path, merge=merge, issue_number=number, alternative=alternative,
        recorded=Path(packet) if packet else None,
        permission=lambda phase, scope, claim: merge or phase not in ('merge', 'closeout'))
    project = cycle.project
    profile = project.draft.profile
    candidate = fixture.candidate
    tested = tree_id(candidate, project.file_modes)
    prepared = []
    def git_request(path, body=None):
        if path.startswith('git/matching-refs/heads/'):
            branch = path.removeprefix('git/matching-refs/heads/')
            sha = remote.ref(profile.repo, branch)
            return [dict(ref='refs/heads/' + branch, object=dict(type='commit', sha=sha))] if sha else []
        if path == 'git/commits/' + profile.revision:
            return dict(sha=profile.revision, tree=dict(sha=profile.project_tree), committer=dict(date='now'))
        if path == 'git/trees':
            if alternative:
                remote.head = fixture.snapshot()['head']
            assert body['base_tree'] == profile.project_tree
            assert [r['path'] for r in body['tree']] == list(PATHS)
            rebuilt = project.baseline | {r['path']: r['content'].encode() for r in body['tree']}
            prepared.append(tree_id(rebuilt, project.file_modes))
            return dict(sha=prepared[-1])
        if path in ('git/commits', 'git/commits/' + remote.head):
            return remote.commit(profile.repo, remote.head)
        if path == 'git/refs':
            return remote.create_ref(profile.repo, body['ref'].removeprefix('refs/heads/'), body['sha'])
        if path == 'pulls':
            return remote.create_draft(profile.repo, body['head'], body['base'], number, body=body['body'])
        assert path.startswith('pulls?')
        return [dict(head=dict(repo=dict(full_name=profile.repo), ref=r['branch'], sha=r['head']),
                     base=dict(repo=dict(full_name=profile.repo), ref=r['base']), state=r['state'],
                     draft=True, number=r['number'], body=r['body']) for r in remote.prs]

    issue = f'repos/{profile.repo}/issues/{number}'
    def https(token, method, path, payload=None):
        if path == 'user':
            return dict(type='User', id=cycle.owner)
        if path.endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=MERGE))
        if path == issue + '/comments' and method == 'POST':
            remote.comments.append(dict(id=55, user=dict(type='User', id=cycle.owner), body=payload['body']))
            remote.effects.append('comment')
            return remote.comments[-1]
        if path.startswith(issue + '/comments?'):
            return [row | dict(issue_url='https://api.github.com/' + issue) for row in remote.comments]
        assert path == issue
        if method == 'PATCH':
            remote.issue.update(payload)
            remote.effects.append('close')
        return remote.github(['--method', 'GET', path]) | dict(updated_at='now', state_reason=remote.issue['state_reason'])

    is_draft = True
    def review_request(method, path, payload=None):
        nonlocal is_draft
        if path == 'graphql':
            if 'mutation' in payload['query']:
                assert payload['variables'] == {'id': 'pilot-pr'}
                assert is_draft
                is_draft = False
                return dict(data={'markPullRequestReadyForReview': {'pullRequest': {'id': 'pilot-pr', 'isDraft': False}}})
            assert payload['variables'] == {'number': 70}
            pr = dict(id='pilot-pr', number=70, state='MERGED' if remote.merged else 'OPEN',
                      headRepository=dict(nameWithOwner=profile.repo), headRefName='setupai/64-' + RUN,
                      baseRefName='main', baseRefOid=profile.revision, headRefOid=remote.head, isDraft=is_draft,
                      commits=dict(nodes=[dict(commit=dict(oid=remote.head, tree=dict(oid=tested)))]),
                      mergeStateStatus='CLEAN', mergeable='MERGEABLE',
                      reviewDecision='REVIEW_REQUIRED' if external and 'review-published' in fixture.seen else None,
                      mergedBy=dict(login='prmAim') if remote.merged else None,
                      reviewThreads=dict(nodes=[], pageInfo=dict(hasNextPage=False)),
                      mergeCommit=dict(oid=MERGE, parents=dict(nodes=[dict(oid=profile.revision), dict(oid=remote.head)]))
                      if remote.merged else None)
            return dict(data=dict(repository=dict(nameWithOwner=profile.repo, viewerPermission='WRITE', pullRequest=pr)))
        if path.endswith('/rules/branches/main?per_page=100'):
            return [dict(type='required_status_checks', parameters=dict(required_status_checks=[
                        dict(context=name, integration_id=15368) for name in cycle.policy['required_checks']])),
                    dict(type='pull_request', parameters=dict(required_approving_review_count=0, required_reviewers=[],
                        require_last_push_approval=False, allowed_merge_methods=['merge']))]
        if method == 'GET':
            assert path == f'repos/{profile.repo}/commits/{remote.head}/check-runs?filter=latest&per_page=100'
            rows = [dict(head_sha=remote.head, status='completed', conclusion='success', app=dict(id=15368), name=n,
                         check_suite=dict(id=suite)) for n, suite in
                    [('checks', 10), ('verify', 11), ('scope / scope', 10), ('scope / scope', 11)]]
            return dict(total_count=len(rows), check_runs=rows)
        assert (method, path, payload) == ('PUT', 'repos/prmAim/orbita/pulls/70/merge',
                                           dict(sha=remote.head, merge_method='merge'))
        return remote.merge({})

    if operator:
        from operator_fixture import use_operator_command
        continue_owner = use_operator_command(tmp_path, cycle, fixture, remote, tested, git_request, https, monkeypatch)
        if alternative:
            monkeypatch.setattr('tools.orbita_runner.CURRENCY_TREE', profile.project_tree)
            monkeypatch.setattr('tools.orbita_operator.CI_WATCHER_TREE', '1' * 40)
            fixture.write_args['watcher'] = candidate[PATHS[0]].decode()
            fixture.write_args['verification_tests'] = candidate[PATHS[1]].decode()

    from tools.cycle_closeout_https import _request as dispatch
    with (patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model),
          patch('tools.orbita_runner.CI_WATCHER_TREE', '1' * 40 if alternative else tested),
          patch.object(project.draft.publisher, '_request', side_effect=git_request),
          patch('tools.cycle_closeout_https._request', side_effect=dispatch if operator else https),
          patch('tools.orbita_pr_gate._request', side_effect=lambda token, *args: review_request(*args))):
        remote.followup = True
        if operator == 'owner':
            from tools.deerflow_engineering import NativeEngineeringRole
            original = NativeEngineeringRole.execute
            class Stopped(BaseException):
                pass
            def stop_at_implementation(role, phase, *args):
                if phase == 'implement':
                    raise Stopped
                return original(role, phase, *args)
            with patch.object(NativeEngineeringRole, 'execute', stop_at_implementation), pytest.raises(Stopped):
                cycle.run(RUN, task=task)
            continue_owner()
            for code, effects in [(75, ['claim','ref']), (76, ['claim','ref','pr'])]:
                with pytest.raises(SystemExit) as lost:
                    cycle.run(RUN, task=task)
                assert lost.value.code == code and remote.effects == effects
            assert 'implement' not in fixture.seen
        if external:
            for _ in range(2):
                assert cycle.run(RUN, task=task)['stop_reason'] == 'github_review_required'
            assert remote.effects == ['claim', 'ref', 'pr'] and is_draft
            assert fixture.seen.count('review-published') == 1
            return
        if merge:
            # GitHub accepted the merge; the process died before reading/persisting its SHA.
            class Interrupted(BaseException):
                pass
            def interrupted(expected):
                remote.merged = True
                remote.effects.append('merge')
                raise Interrupted
            with patch.object(remote, 'merge', side_effect=interrupted), pytest.raises(Interrupted):
                cycle.run(RUN, task=task)
            assert cycle.recovery.progress('orbita-window:' + RUN + ':ci')['active'] == 'main'
            from dataclasses import replace
            cycle.project = replace(project, review=Mock(side_effect=AssertionError('PR already merged')))
        result = cycle.run(RUN, task=task)
        assert result['next_action'] == ('closeout_confirmed' if merge else 'wait_merge'), result.get('completion', result['stop_reason'])
        assert remote.effects == ['claim', 'ref', 'pr'] + (['merge', 'comment', 'close'] if merge else [])
        assert prepared == [tested] and result['engineering']['tree'] == tested
        before = list(fixture.seen), list(remote.effects)
        import shutil
        shutil.rmtree(project.workspace)
        resumed = cycle.run(RUN, task=task)
        assert resumed['next_action'] == result['next_action']
        if operator:
            key = 'owner-edits:' if operator == 'owner' else 'operator-edits:'
            assert cycle.recovery.progress(key+RUN) == {p: candidate[p].decode() for p in PATHS}
        else:
            assert project.files() == candidate
        assert (fixture.seen, remote.effects) == before
        if operator == 'owner':
            assert fixture.owner_broker_trees == [tested]
            assert sorted(fixture.seen) == sorted(['plan', 'review-standards', 'review-spec', 'pr', 'review-published'])
        if merge:
            completion = result['completion']
            if number == 64:
                assert fixture.seen.count('review-published') == 1
                assert result['approvals']['role_review']['head'] == remote.head
                assert result['approvals']['github_review'] is None
            assert completion['closeout']['readback']['state'] == 'closed'
            assert {r['head_sha'] for r in completion['main_ci']['runs']} == {MERGE}


def test_remote_commit_tree_must_match_local_baseline(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path)
    github = cycle.github
    cycle.github = lambda args: (dict(sha=cycle.revision, tree=dict(sha='b' * 40))
        if '/git/commits/' in args[-1] else github(args))
    cycle.post = Mock()
    with patch('deerflow.subagents.executor.create_chat_model', side_effect=AssertionError('model called')):
        result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'orbita_identity_changed'
    assert cycle.recovery.progress('profile:' + RUN) == result
    cycle.post.assert_not_called()
    assert remote.effects == fixture.seen == []


def test_wrong_publisher_account_stops_before_claim(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path)
    with patch('tools.cycle_closeout_https._request', return_value=dict(type='User', id=456)):
        assert cycle.run(RUN, task=task)['stop_reason'] == 'authorization_revoked'
    assert remote.effects == fixture.seen == []


def test_model_change_revokes_existing_approval(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path)
    fixture.role.app_config.models[0].model = 'different'
    assert cycle.run(RUN, task=task)['stop_reason'] == 'orbita_scope_changed'
    assert remote.effects == fixture.seen == []

def test_pilot_preserves_blocked_result_without_retrying(tmp_path, monkeypatch):
    cycle, fixture, remote, task = pilot(tmp_path, issue_number=64)
    replies = [dict(plan={'addition': ['regression']}), dict(status='blocked', reason='incomplete input')]
    execute = Mock(side_effect=[dict(result=json.dumps(reply)) for reply in replies])
    monkeypatch.setattr(fixture.role, 'execute', execute)
    progress = cycle.recovery.progress
    class Interrupted(BaseException):
        pass
    def interrupt_profile_save(key, update=None):
        if key == 'profile:' + RUN and update and 'engineering' in update:
            raise Interrupted()
        return progress(key, update)
    with patch.object(cycle.recovery, 'progress', side_effect=interrupt_profile_save), pytest.raises(Interrupted):
        cycle.run(RUN, task=task)
    for _ in range(2):
        result = cycle.run(RUN, task=task)
        assert result['next_action'] == 'stop' and result['stop_reason'] == 'implementation_blocked'
        assert [call.args[0] for call in execute.call_args_list] == ['plan', 'implement']
        assert len(result['engineering']['checks']) == 1
        assert json.loads(result['engineering']['artifacts'][-1]['result']) == replies[-1]
        assert remote.effects == ['claim']


def test_pilot_exhausts_only_two_repairs(tmp_path):
    cycle, fixture, remote, task = pilot(tmp_path)
    project = cycle.project
    from dataclasses import replace
    # Continue returning RED even after a candidate has been written.
    cycle.project = replace(project, check=lambda **kw: project.check(**kw) | dict(status='failure'))
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model):
        result = cycle.run(RUN, task=task)
        assert result['stop_reason'] == 'repair_budget_exhausted'
        assert len(result['engineering']['checks']) == 4  # RED plus three candidate checks
        calls = list(fixture.seen)
        assert cycle.run(RUN, task=task)['stop_reason'] == 'repair_budget_exhausted'
        assert fixture.seen == calls
    assert remote.effects == ['claim']
def test_pilot_refuses_unsupervised_claim(tmp_path, monkeypatch):
    cycle, fixture, remote, task = pilot(tmp_path)
    monkeypatch.delenv('SETUPAIV2_ORBITA_WORKER', raising=False)
    result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'pilot_worker_required'
    assert remote.effects == fixture.seen == []
