"""Native profile integration; only remote transports and provider are fixtures."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json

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

    def __init__(self, fixture):
        self.fixture = fixture
        self.comments, self.prs, self.refs, self.receipts = [], [], {}, {}
        self.merged = False
        self.followup = False
        self.deliveries = {}
        self.effects = []
        self.issue = dict(repository='fixture/orbita', issue_number=1, revision='criteria-v1',
            criteria=['addition'], checked=[], state='open', state_reason=None, main_sha=MERGE,
            version=1, url='https://github.com/fixture/orbita/issues/1')

    def github(self, args):
        if args[0] == 'graphql':
            return [dict(data=dict(repository=dict(issue=dict(
                linkedBranches=dict(totalCount=0), closedByPullRequestsReferences=dict(totalCount=0),
                timelineItems=dict(totalCount=1, pageInfo=dict(hasNextPage=False, endCursor=None),
                    nodes=[dict(id='event1', __typename='LabeledEvent', label=dict(id='label1'),
                                actor=dict(__typename='User', databaseId=123))])))))]
        path = args[-1]
        row = dict(number=1, state=self.issue['state'], user=dict(type='User', id=123),
            repository_url='https://api.github.com/repos/fixture/orbita', assignees=[],
            labels=[dict(name='ready-for-agent', node_id='label1')], body='', comments=len(self.comments),
            issue_dependencies_summary=dict(total_blocked_by=0, blocked_by=0))
        if '/issues?' in path:
            return [[row]] if row['state'] == 'open' else (
                [[row | dict(number=2, state='open', comments=0)]] if self.followup else [[]])
        if path.endswith('/issues/1'):
            return row
        if '/comments?' in path:
            return [list(self.comments)] if '/issues/1/' in path else [[]]
        if '/blocked_by?' in path:
            return [[]]
        raise AssertionError(path)

    def post(self, repo, number, body):
        assert (repo, number) == ('fixture/orbita', 1)
        row = dict(id=42, body=body, user=dict(type='User', id=123), created_at='now', updated_at='now')
        self.comments.append(row)
        self.effects.append('claim')
        return row

    def ref(self, repo, branch):
        return self.fixture.profile.revision if branch == 'main' else self.refs.get(branch)

    def prepare(self, claim, profile, data, *, tested_tree):
        assert tested_tree == self.fixture.snapshot()['tree']
        return 'c' * 40

    def commit(self, repo, head):
        return dict(sha=head, tree=dict(sha=self.fixture.snapshot()['tree']),
                    parents=[dict(sha=self.fixture.profile.revision)])

    def create_ref(self, repo, branch, head):
        self.refs[branch] = head
        self.effects.append('ref')

    def drafts(self, repo, branch):
        return list(self.prs)

    def create_draft(self, repo, branch, base, number, *, body=None):
        self.prs.append(dict(repo=repo, base_repo=repo, branch=branch, base=base, head='c' * 40,
                             state='open', draft=True, number=7, body=body))
        self.effects.append('pr')

    def review(self, expected):
        return expected | dict(draft=False, state='open', review_decision='APPROVED',
            review_head=expected['head'], independent_review=True, mergeable=True,
            checks=[dict(name='regression', head=expected['head'], status='success')])

    def observe(self, expected):
        if isinstance(expected, str):
            return self.deliveries.get(expected)
        return expected | dict(merged=self.merged, merge_commit=MERGE if self.merged else None)

    def deliver(self, operation, task):
        assert task['issue_number'] == 2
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

    def apply(self, kind, operation, binding, expected, payload):
        assert all(self.issue[k] == v for k, v in expected.items())
        assert operation not in self.receipts
        if kind == 'criteria':
            self.issue['checked'] = payload['mark_checked']
        elif kind == 'close':
            self.issue.update(state='closed', state_reason='completed')
        self.issue['version'] += 1
        self.receipts[operation] = dict(binding=binding, url=self.issue['url'], version=self.issue['version'])
        self.effects.append(kind)

    def ci(self, path):
        row = dict(id=1, workflow_id=10, path='.github/workflows/ci.yml',
            repository=dict(full_name='fixture/orbita'), head_branch='main', head_sha=MERGE,
            event='push', run_attempt=1, status='completed', conclusion='success',
            html_url='https://github.com/fixture/orbita/actions/runs/1')
        return dict(total_count=1, workflow_runs=[row]) if '?' in path else row


def fixture_cycle(root, *, merge=True):
    from tools.profile_cycle import ProfileCycle
    work = root / 'work'
    work.mkdir()
    fixture = arithmetic_fixture(work)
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
    assert remote.effects == ['claim', 'ref', 'pr', 'merge', 'criteria', 'comment', 'close', 'dispatch']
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
