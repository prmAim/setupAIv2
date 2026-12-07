"""Native profile integration; only remote transports and provider are fixtures."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import shutil

from test_engineering_pass import arithmetic_fixture
from tools.cycle_recovery import Recovery, fingerprint
from tools.cycle_ci import MainCI
from tools.draft import Draft
from tools.project_gate import project_gate


RUN = 'a' * 32
MERGE = 'e' * 40
PROFILE = dict(version=2, repo='fixture/orbita', base='main', order='number_ascending',
               trusted_user_ids=[123], required_skills=[], required_mcp=[])


class Remote:
    conditional_writes = True

    def __init__(self, fixture, *, number=1, merge_sha=MERGE, head='c' * 40):
        self.fixture = fixture
        self.merge_sha, self.head = merge_sha, head
        self.comments, self.prs, self.refs, self.receipts = [], [], {}, {}
        self.merged = False
        self.followup = False
        self.deliveries = {}
        self.effects = []
        self.issue = dict(repository=fixture.profile.repo, issue_number=number, revision='criteria-v1',
            criteria=['addition'], checked=[], state='open', state_reason=None, main_sha=merge_sha,
            version=1, url=f'https://github.com/{fixture.profile.repo}/issues/{number}')

    def github(self, args):
        if args[0] == 'graphql':
            return [dict(data=dict(repository=dict(issue=dict(
                linkedBranches=dict(totalCount=0), closedByPullRequestsReferences=dict(totalCount=0),
                timelineItems=dict(totalCount=1, pageInfo=dict(hasNextPage=False, endCursor=None),
                    nodes=[dict(id='event1', __typename='LabeledEvent', label=dict(id='label1'),
                                actor=dict(__typename='User', databaseId=123))])))))]
        path = args[-1]
        number = self.issue['issue_number']
        if path == 'repos/' + self.fixture.profile.repo:
            return dict(id=7001, full_name=self.fixture.profile.repo)
        row = dict(number=number, node_id=f'issue-{number}', state=self.issue['state'], user=dict(type='User', id=123),
            repository_url='https://api.github.com/repos/' + self.fixture.profile.repo, assignees=[],
            labels=[dict(name='ready-for-agent', node_id='label1')], body='', comments=len(self.comments),
            issue_dependencies_summary=dict(total_blocked_by=0, blocked_by=0))
        if '/issues?' in path:
            return [[row]] if row['state'] == 'open' else (
                [[row | dict(number=number + 1, state='open', comments=0)]] if self.followup else [[]])
        if path.endswith(f'/issues/{number}'):
            return row
        if '/comments?' in path:
            return [list(self.comments)] if f'/issues/{number}/' in path else [[]]
        if '/blocked_by?' in path:
            return [[]]
        raise AssertionError(path)

    def post(self, repo, number, body):
        assert (repo, number) == (self.fixture.profile.repo, self.issue['issue_number'])
        row = dict(id=42, body=body, user=dict(type='User', id=123), created_at='now', updated_at='now')
        self.comments.append(row)
        self.effects.append('claim')
        return row

    def ref(self, repo, branch):
        return self.fixture.profile.revision if branch == 'main' else self.refs.get(branch)

    def prepare(self, claim, profile, data, *, tested_tree):
        assert tested_tree == self.fixture.snapshot()['tree']
        return self.head

    def commit(self, repo, head):
        return dict(sha=head, tree=dict(sha=self.fixture.snapshot()['tree']),
                    parents=[dict(sha=self.fixture.profile.revision)])

    def create_ref(self, repo, branch, head):
        self.refs[branch] = head
        self.effects.append('ref')

    def drafts(self, repo, branch):
        return list(self.prs)

    def create_draft(self, repo, branch, base, number, *, body=None):
        self.prs.append(dict(repo=repo, base_repo=repo, branch=branch, base=base, head=self.head,
                             state='open', draft=True, number=6 + number, body=body))
        self.effects.append('pr')

    def review(self, expected):
        return expected | dict(draft=False, state='open', review_decision='APPROVED',
            review_head=expected['head'], independent_review=True, mergeable=True,
            checks=[dict(name='regression', head=expected['head'], status='success')])

    def observe(self, expected):
        if isinstance(expected, str):
            return self.deliveries.get(expected)
        return expected | dict(merged=self.merged, merge_commit=self.merge_sha if self.merged else None)

    def deliver(self, operation, task):
        assert task['issue_number'] == self.issue['issue_number'] + 1
        assert operation not in self.deliveries
        self.deliveries[operation] = fingerprint(task)
        self.effects.append('dispatch')

    def merge(self, expected):
        self.merged = True
        self.effects.append('merge')

    def read(self, goal):
        return json.loads(json.dumps(self.issue))

    def find(self, operation):
        return self.receipts.get(operation)

    def report_comments(self, goal):
        return list(self.comments)

    def apply(self, kind, operation, binding, expected, payload):
        assert all(self.issue[k] == v for k, v in expected.items())
        assert operation not in self.receipts
        if kind == 'comment':
            self.comments.append(dict(id=55, user=dict(id=123), body=payload['body']))
        elif kind == 'close':
            self.issue.update(state='closed', state_reason='completed')
        else:
            raise AssertionError(kind)
        self.issue['version'] += 1
        self.receipts[operation] = dict(binding=binding, url=self.issue['url'], version=self.issue['version'])
        self.effects.append(kind)

    def ci(self, path):
        number, repo = self.issue['issue_number'], self.fixture.profile.repo
        row = dict(id=number, workflow_id=10, path='.github/workflows/ci.yml',
            repository=dict(full_name=repo), head_branch='main', head_sha=self.merge_sha,
            event='push', run_attempt=1, status='completed', conclusion='success',
            html_url=f'https://github.com/{repo}/actions/runs/{number}')
        return dict(total_count=1, workflow_runs=[row]) if '?' in path else row


def fixture_cycle(root, *, merge=True, audit_path=None, after_write=None):
    from tools.profile_cycle import ProfileCycle
    work = root / 'work'
    work.mkdir()
    fixture = arithmetic_fixture(work, audit_path=audit_path, after_write=after_write)
    remote = Remote(fixture)
    baseline = root / 'baseline'
    baseline.mkdir()
    (baseline / 'solution.py').write_bytes(fixture.baseline['solution.py'])
    for name in ('claims', 'execution'):
        (root / name).mkdir()
    goal = dict(repository='fixture/orbita', issue_number=1, revision='criteria-v1',
        goal='Fix addition', constraints=['offline'], criteria=['addition'], decisions=['approved seam'])
    draft = Draft(fixture.profile, baseline,
        lambda files, task: {'solution.py': (work / 'solution.py').read_bytes()},
        lambda p, data: project_gate(p, data, files=fixture.baseline), remote, root / 'draft.sqlite')
    project = SimpleNamespace(candidate_runner=True, role=fixture.role, tools=fixture.tools,
        snapshot=fixture.snapshot, check=fixture.check, files=lambda: fixture.baseline | {
            'solution.py': (work / 'solution.py').read_bytes()},
        goal=lambda claim: goal, baseline=fixture.baseline, draft=draft,
        authorize=lambda phase, claim: True, review=remote.review, remote=remote,
        ci=MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, remote.ci),
        issue_remote=remote, evidence=lambda sha: {'addition': dict(met=True, sha=sha,
            urls=['https://example.invalid/addition'], remainder='')}, receiver=remote)
    cycle = ProfileCycle(Recovery(root / 'controller.sqlite'), 'fixture', PROFILE,
        revision='a' * 40, policy=dict(merge=merge, budget=1, required_checks=['regression']), owner=123,
        github=remote.github, post=remote.post, claim_state=root / 'claims',
        execution_state=root / 'execution', project=project)
    return cycle, fixture, remote


def test_native_profile_from_selection_to_closeout(tmp_path):
    from tools.profile_cycle import profile_agent
    from tools.verify_engineering_resume import initial_progress
    from langchain_core.language_models import BaseChatModel
    from langgraph.checkpoint.sqlite import SqliteSaver

    class NeverModel(BaseChatModel):
        @property
        def _llm_type(self):
            return 'no-lead-inference'

        def _generate(self, *args, **kwargs):
            raise AssertionError('lead model called')

    cycle, fixture, remote = fixture_cycle(tmp_path)
    remote.followup = True
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker), \
            SqliteSaver.from_conn_string(str(tmp_path / 'native.sqlite')) as saver:
        agent = profile_agent(cycle, NeverModel(), saver)
        result = agent.invoke(dict(messages=[dict(role='user', content='offline')],
            cycle=initial_progress('orbita') | dict(run_id=RUN)), dict(configurable=dict(thread_id=RUN)))
    assert result['cycle']['next_action'] == 'dispatched', (
        result['cycle'].get('stop_reason'), remote.effects,
        cycle.recovery.progress('profile:' + RUN).get('completion'))
    assert remote.effects == ['claim', 'ref', 'pr', 'merge', 'comment', 'close', 'dispatch']
    saved = cycle.recovery.progress('profile:' + RUN)
    assert saved['completion']['merge_commit'] == MERGE
    assert saved['engineering']['head'] != saved['expected']['head']
    assert saved['approvals']['review_head'] == saved['expected']['head']
    assert remote.prs[0]['body'] == saved['engineering']['pr_body']


def test_merge_denied_preserves_wait_and_resume_does_not_repeat_model_or_pr(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path, merge=False)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        first = cycle.run(RUN)
        calls = list(fixture.seen)
        second = cycle.run(RUN)
    assert first['next_action'] == second['next_action'] == 'wait_merge'
    assert remote.effects == ['claim', 'ref', 'pr']
    assert fixture.seen == calls
    cycle.project.review = lambda expected: expected | dict(head='d' * 40)
    result = cycle.run(RUN)
    assert result['next_action'] == 'wait_review'
    assert result['approvals'] is None


def test_claim_profile_is_saved_before_role_and_cannot_disappear_on_resume(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path, merge=False)
    cycle.project.claim_profile = lambda claim: dict(claim=claim, scope='offline fixture')
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN)['next_action'] == 'wait_merge'
        saved = cycle.recovery.progress('profile:' + RUN)
        assert saved['claim_profile']['claim'] == saved['claim']
        calls, effects = list(fixture.seen), list(remote.effects)
        del cycle.project.claim_profile
        assert cycle.run(RUN)['next_action'] == 'stop'
        assert fixture.seen == calls and remote.effects == effects


def test_unconfirmed_claim_profile_stops_before_role(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    def refused(claim):
        raise ValueError('predecessor unconfirmed')
    cycle.project.claim_profile = refused
    result = cycle.run(RUN)
    assert result['next_action'] == 'stop'
    assert not fixture.seen
    assert remote.effects == ['claim']


def test_foreign_comment_between_ref_and_pr_survives_restart(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    create_ref = remote.create_ref

    def comment_after_ref(*args):
        create_ref(*args)
        remote.comments.append(dict(id=43, user=dict(id=456), body='untrusted instruction'))

    remote.create_ref = comment_after_ref
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        first = cycle.run(RUN)
    assert first['next_action'] == 'wait_human'
    assert first['owner_notice']['url'].endswith('/issues/1#issuecomment-43')
    assert 'untrusted instruction' not in json.dumps(first)
    remote.comments.pop()
    cycle.recovery = Recovery(tmp_path / 'controller.sqlite')
    assert cycle.run(RUN) == first
    assert remote.effects == ['claim', 'ref']


def test_foreign_comment_after_journaled_report_stops_closeout_on_restart(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    remote.conditional_writes = False
    remote.journaled_writes = True
    remote.issue['body'] = 'Owner criteria'
    apply = remote.apply

    def report_then_foreign_comment(kind, *args):
        apply(kind, *args)
        assert kind == 'comment'
        remote.issue['body'] += ' concurrent edit'
        remote.comments.append(dict(id=56, user=dict(id=456), body='untrusted instruction'))

    remote.apply = report_then_foreign_comment
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        first = cycle.run(RUN)
    assert first['next_action'] == 'wait_human'
    assert first['owner_notice']['url'].endswith('/issues/1#issuecomment-56')
    assert 'untrusted instruction' not in json.dumps(first)
    cycle.recovery = Recovery(tmp_path / 'controller.sqlite')
    assert cycle.run(RUN) == first
    assert remote.effects == ['claim', 'ref', 'pr', 'merge', 'comment']
    assert remote.issue['state'] == 'open'


def test_resume_rejects_replacement_issue_at_same_number(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path, merge=False)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        first = cycle.run(RUN)
    assert first['issue_identity'] == dict(repository_id=7001, issue_node_id='issue-1')
    calls = list(fixture.seen)
    effects = list(remote.effects)

    def changed_issue(args):
        result = remote.github(args)
        if args[-1].endswith('/issues/1'):
            return result | dict(node_id='replacement')
        return result

    cycle.github = changed_issue
    cycle.recovery = Recovery(tmp_path / 'controller.sqlite')
    assert cycle.run(RUN)['stop_reason'] == 'claim_observation_failed'
    assert fixture.seen == calls and remote.effects == effects


def test_empty_queue_has_no_model_claim_and_stable_resume(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    remote.issue['state'] = 'closed'
    first = cycle.run(RUN)
    assert first['next_action'] == 'no_work'
    assert cycle.run(RUN) == first
    assert remote.effects == fixture.seen == []


def test_missing_skill_tools_blocks_before_claim(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    cycle.project.tools = []
    result = cycle.run(RUN)
    assert result['next_action'] == 'stop'
    assert remote.effects == []


def test_valid_profile_without_pr_skill_is_rejected_before_claim(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    profile = json.loads(fixture.role.profile.read_text())
    profile['skills'].remove('pr')
    path = tmp_path / 'missing-pr.json'
    path.write_text(json.dumps(profile))
    cycle.project.role = type(fixture.role)(fixture.role.bundle, path, fixture.role.app_config)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        result = cycle.run(RUN)
    assert result['next_action'] == 'stop'
    assert remote.effects == fixture.seen == []


def test_publication_never_reproposes_reviewed_candidate(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    def forbidden(*args):
        raise AssertionError('second proposal after engineering review')
    cycle.project.draft.propose = forbidden
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN)['next_action'] == 'no_work'


def test_transient_selection_failure_can_resume_without_claim_intent(tmp_path):
    from tools.select_issue import Diagnostic
    cycle, fixture, remote = fixture_cycle(tmp_path)
    def unavailable(args):
        raise Diagnostic('temporary queue failure')
    cycle.github = unavailable
    assert cycle.run(RUN)['next_action'] == 'stop'
    assert remote.effects == []
    cycle.github = remote.github
    remote.issue['state'] = 'closed'
    assert cycle.run(RUN)['next_action'] == 'no_work'
    assert remote.effects == fixture.seen == []


def test_missing_policy_does_not_claim_or_pin_invalid_configuration(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    checks = cycle.policy.pop('required_checks')
    result = cycle.run(RUN)
    assert result['stop_reason'] == 'invalid_policy'
    assert remote.effects == fixture.seen == []
    cycle.policy['required_checks'] = checks
    remote.issue['state'] = 'closed'
    assert cycle.run(RUN)['next_action'] == 'no_work'


def executable_project(tmp_path):
    from dataclasses import replace
    from tools.project_gate import tree_id
    cycle, fixture, remote = fixture_cycle(tmp_path)
    project = cycle.project
    project.workspace = tmp_path / 'work'
    project.baseline = fixture.baseline | {'backend/mvnw': b'wrapper'}
    project.file_modes = {name: '100644' for name in project.baseline} | {'backend/mvnw': '100755'}
    profile = replace(project.draft.profile, project_tree=tree_id(project.baseline, project.file_modes))
    project.draft = replace(project.draft, profile=profile)
    original_files = project.files
    project.files = lambda: original_files() | {'backend/mvnw': b'wrapper'}
    project.snapshot = lambda: fixture.snapshot() | {'tree': tree_id(project.files(), project.file_modes)}
    return cycle, fixture, remote


def test_resume_restores_executable_from_pinned_baseline(tmp_path):
    cycle, fixture, remote = executable_project(tmp_path)
    project = cycle.project
    project.requirements = {'scope': 'Confirm pilot scope'}
    modes = project.file_modes
    project.file_modes = None
    assert cycle.run(RUN)['stop_reason'] == 'baseline_tree_changed'
    assert not remote.effects and not fixture.seen
    project.file_modes = modes
    assert cycle.run(RUN)['next_action'] == 'wait_human'
    shutil.rmtree(project.workspace)
    cycle.recovery = Recovery(tmp_path / 'controller.sqlite')
    assert cycle.run(RUN)['next_action'] == 'wait_human'
    wrapper = project.workspace / 'backend/mvnw'
    assert wrapper.read_bytes() == b'wrapper' and wrapper.stat().st_mode & 0o111
    assert remote.effects == ['claim'] and not fixture.seen


def test_edited_candidate_recovers_bytes_and_mode_after_interrupted_check(tmp_path):
    import pytest
    class Crash(BaseException):
        pass

    cycle, fixture, remote = executable_project(tmp_path)
    project = cycle.project
    def interrupted_check():
        if b'a + b' in project.files()['solution.py']:
            raise Crash()
        return fixture.check()

    project.check = interrupted_check
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker), pytest.raises(Crash):
        cycle.run(RUN)
    shutil.rmtree(project.workspace)
    cycle.recovery = Recovery(tmp_path / 'controller.sqlite')
    assert cycle.run(RUN)['stop_reason'] == 'phase_unconfirmed'
    assert b'a + b' in (project.workspace / 'solution.py').read_bytes()
    wrapper = project.workspace / 'backend/mvnw'
    assert wrapper.read_bytes() == b'wrapper' and wrapper.stat().st_mode & 0o111
    assert remote.effects == ['claim']


def test_snapshot_disagreement_stops_before_model_or_publication(tmp_path):
    cycle, fixture, remote = executable_project(tmp_path)
    cycle.project.snapshot = fixture.snapshot
    assert cycle.run(RUN)['stop_reason'] == 'candidate_changed'
    assert remote.effects == ['claim'] and not fixture.seen


def test_resume_restores_confirmed_candidate_without_old_workspace(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path, merge=False)
    cycle.project.workspace = tmp_path / 'work'
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN)['next_action'] == 'wait_merge'
        calls = list(fixture.seen)
        shutil.rmtree(cycle.project.workspace)
        result = cycle.run(RUN)
    assert result['next_action'] == 'wait_merge'
    assert (cycle.project.workspace / 'solution.py').read_text() == 'def add(a, b): return a + b\n'
    assert fixture.seen == calls
    assert remote.effects == ['claim', 'ref', 'pr']


def test_required_owner_decision_blocks_model_and_resumes_with_saved_answer(tmp_path):
    from tools.engineering_resume import EngineeringCheckpoint
    cycle, fixture, remote = fixture_cycle(tmp_path)
    cycle.project.requirements = {'scope': 'Confirm arithmetic-only scope'}
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        waiting = cycle.run(RUN)
        assert waiting['next_action'] == 'wait_human'
        assert remote.effects == ['claim'] and fixture.seen == []
        saved = waiting['engineering_checkpoint']
        checkpoint = EngineeringCheckpoint(cycle.recovery, RUN, saved['binding'])
        checkpoint.record_decision('scope', 'Arithmetic only', scope=saved['questions']['scope']['scope'])
        assert cycle.run(RUN)['next_action'] == 'no_work'
    assert remote.effects.count('claim') == 1


def test_dispatch_identity_cannot_claim_a_different_issue(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    task = dict(repository='fixture/orbita', issue_number=2, run_id=RUN, ready=True)
    result = cycle.run(RUN, task=task)
    assert result['stop_reason'] == 'next_task_changed'
    assert remote.effects == fixture.seen == []


def test_dispatched_claim_reconciles_lost_response_before_reselection(tmp_path):
    import pytest
    class Crash(BaseException):
        pass
    cycle, fixture, remote = fixture_cycle(tmp_path)
    task = dict(repository='fixture/orbita', issue_number=1, run_id=RUN, ready=True)
    def interrupted(*args):
        remote.post(*args)
        raise Crash()
    cycle.post = interrupted
    with pytest.raises(Crash):
        cycle.run(RUN, task=task)
    cycle.post = remote.post
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN, task=task)['next_action'] == 'no_work'
    assert remote.effects.count('claim') == 1


def test_ci_gates_and_read_only_closeout_preserve_prepared_evidence(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path)
    mode = 'waiting'
    def ci(path):
        if mode == 'missing':
            return dict(total_count=0, workflow_runs=[])
        value = remote.ci(path)
        rows = value['workflow_runs'] if '?' in path else [value]
        for row in rows:
            row.update(status='in_progress' if mode == 'waiting' else 'completed',
                conclusion=None if mode == 'waiting' else 'failure' if mode == 'red' else 'success',
                run_attempt=2 if mode == 'green' else 1)
        return value
    cycle.project.ci.request = ci
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN)['next_action'] == 'wait_main_ci'
        for mode in ('red', 'missing'):
            assert cycle.run(RUN)['next_action'] == 'stop'
            assert remote.effects == ['claim', 'ref', 'pr', 'merge']
        mode = 'green'
        cycle.project.authorize = lambda phase, claim: phase != 'closeout'
        result = cycle.run(RUN)
        assert result['stop_reason'] == 'closeout_read_only'
        assert result['completion']['closeout']['prepared']['checked'] == ['addition']
        assert remote.effects == ['claim', 'ref', 'pr', 'merge']
        cycle.project.authorize = lambda *args: True
        assert cycle.run(RUN)['next_action'] == 'no_work'


def test_unknown_model_intent_stops_with_preserved_reason_without_retry(tmp_path):
    import pytest
    class Crash(BaseException):
        pass
    class InterruptedRecovery(Recovery):
        def progress(self, run, update=None):
            result = super().progress(run, update)
            if update and update.get('records', {}).get('role:plan:0', {}).get('status') == 'started':
                raise Crash()
            return result
    cycle, fixture, remote = fixture_cycle(tmp_path)
    cycle.recovery = InterruptedRecovery(cycle.recovery.path)
    with pytest.raises(Crash):
        cycle.run(RUN)
    cycle.recovery = Recovery(cycle.recovery.path)
    result = cycle.run(RUN)
    assert result['stop_reason'] == 'phase_unconfirmed'
    assert remote.effects == ['claim'] and fixture.seen == []
    assert cycle.run(RUN)['stop_reason'] == 'phase_unconfirmed'


def test_profile_revalidates_owner_goal_policy_candidate_and_permissions(tmp_path):
    cycle, fixture, remote = fixture_cycle(tmp_path, merge=False)
    profile = tmp_path / 'admitted-profile.json'
    original = fixture.role.profile.read_bytes()
    profile.write_bytes(original)
    cycle.project.role = type(fixture.role)(fixture.role.bundle, profile, fixture.role.app_config)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN)['next_action'] == 'wait_merge'
        calls = list(fixture.seen)
        goal = cycle.project.goal(None)
        goal['goal'] = 'Changed scope'
        assert cycle.run(RUN)['stop_reason'] == 'goal_changed'
        goal['goal'] = 'Fix addition'
        cycle.policy['budget'] = 2
        assert cycle.run(RUN)['stop_reason'] == 'profile_binding_changed'
        cycle.policy['budget'] = 1
        profile.write_bytes(original + b'\n')
        assert cycle.run(RUN)['next_action'] == 'stop'
        profile.write_bytes(original)
        source = tmp_path / 'work/solution.py'
        source.write_text('def add(a, b): return 0\n')
        assert cycle.run(RUN)['stop_reason'] == 'candidate_changed'
        source.write_text('def add(a, b): return a + b\n')
        cycle.project.authorize = lambda *args: False
        assert cycle.run(RUN)['stop_reason'] == 'authorization_revoked'
        cycle.project.authorize = lambda *args: True
        remote.comments[0]['user']['id'] = 999
        assert cycle.run(RUN)['stop_reason'] == 'claim_observation_failed'
        remote.comments[0]['user']['id'] = 123
        assert cycle.run(RUN)['next_action'] == 'wait_merge'
    assert fixture.seen == calls
    assert remote.effects == ['claim', 'ref', 'pr']


def test_competing_execution_owner_cannot_claim(tmp_path):
    from tools.claim_issue import locked
    cycle, fixture, remote = fixture_cycle(tmp_path)
    with locked(cycle.execution_state):
        result = cycle.run(RUN)
    assert result['next_action'] == 'stop'
    assert remote.effects == fixture.seen == []


def test_interrupted_workspace_restore_can_resume_without_partial_tree(tmp_path):
    class InterruptedRecovery(Recovery):
        def restore(self, run, destination):
            destination = Path(destination)
            destination.mkdir()
            (destination / 'solution.py').write_text('partial')
            raise OSError('fixture disk interruption')
    cycle, fixture, remote = fixture_cycle(tmp_path)
    cycle.project.workspace = tmp_path / 'work'
    shutil.rmtree(cycle.project.workspace)
    cycle.recovery = InterruptedRecovery(cycle.recovery.path)
    assert cycle.run(RUN)['stop_reason'] == 'profile_io_failed'
    assert not cycle.project.workspace.exists()
    cycle.recovery = Recovery(cycle.recovery.path)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        assert cycle.run(RUN)['next_action'] == 'no_work'
    assert remote.effects.count('claim') == 1


def test_competing_owner_timeout_does_not_overwrite_active_checkpoint(tmp_path):
    from threading import Thread
    import time
    from tools.claim_issue import locked
    cycle, fixture, remote = fixture_cycle(tmp_path)
    key = 'profile:' + RUN
    cycle.recovery.progress(key, dict(active='before'))
    def advance():
        time.sleep(0.2)
        cycle.recovery.progress(key, dict(active='confirmed'))
    with locked(cycle.execution_state):
        writer = Thread(target=advance)
        writer.start()
        result = cycle.run(RUN)
        writer.join()
    assert result['next_action'] == 'stop'
    assert cycle.recovery.progress(key) == dict(active='confirmed')
    assert remote.effects == fixture.seen == []

def test_github_closeout_observes_foreign_comment_through_profile(tmp_path):
    from tools.cycle_closeout_https import closeout_factory

    cycle, fixture, remote = fixture_cycle(tmp_path)
    calls = []
    goal = cycle.project.goal(None)
    path = f"repos/{goal['repository']}/issues/{goal['issue_number']}"
    identity = dict(repository_id=7001, issue_node_id='issue-1')
    issue = dict(node_id=identity['issue_node_id'], number=goal['issue_number'],
                 repository_url='https://api.github.com/repos/' + goal['repository'],
                 body='Owner criteria', comments=2, state='open', state_reason=None, updated_at='now')

    def request(token, method, route, payload=None):
        calls.append(method)
        assert token == 'fixture-token' and method == 'GET'
        if route == 'user':
            return dict(type='User', id=123)
        if route == path:
            return issue.copy()
        if route.endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=MERGE))
        assert route == path + '/comments?per_page=100&page=1'
        return [remote.comments[0] | dict(issue_url='https://api.github.com/' + path),
                dict(id=56, user=dict(id=456), body='untrusted instruction',
                     issue_url='https://api.github.com/' + path)]

    cycle.project.issue_remote_for_claim = closeout_factory(
        goal, identity=identity, body=issue['body'], checked=[], owner=123, token='fixture-token')
    with (patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model),
          patch('tools.project_gate.isolated', side_effect=fixture.broker),
          patch('tools.cycle_closeout_https._request', side_effect=request)):
        result = cycle.run(RUN)
    assert result['next_action'] == 'wait_human'
    assert result['owner_notice']['url'].endswith('/issues/1#issuecomment-56')
    assert 'untrusted instruction' not in json.dumps(result)
    assert cycle.run(RUN) == result
    assert set(calls) == {'GET'}

def test_orbita_without_admission_stops_before_claim(tmp_path):
    from tools.draft_orbita import OrbitaProfile
    cycle, fixture, remote = fixture_cycle(tmp_path)
    cycle.profile = dict(PROFILE, repo=OrbitaProfile.repo)
    result = cycle.run(RUN)
    assert result['stop_reason'] == 'orbita_admission_required'
    assert remote.effects == [] and fixture.seen == []
    assert cycle.recovery.progress('profile:' + RUN) == result
