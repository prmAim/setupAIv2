"""Operator-owned profile controller. Imports never construct live adapters."""
import json
import re
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from tools.cycle_recovery import canonical, fingerprint, finish_cycle, review_ready
from tools.select_issue import Diagnostic, select


class ProfileCycle:
    def __init__(self, recovery, name, profile, *, revision, policy, owner,
                 github, post, claim_state, execution_state, project):
        self.recovery, self.name, self.profile = recovery, name, profile
        self.revision, self.policy, self.owner = revision, policy, owner
        self.github, self.post = github, post
        self.claim_state, self.execution_state = claim_state, execution_state
        self.project = project

    def run(self, run):
        if not isinstance(run, str) or not re.fullmatch('[a-f0-9]{32}', run):
            raise ValueError('invalid_run')
        key = 'profile:' + run
        state = self.recovery.progress(key) or {}
        def save(**changes):
            state.update(changes)
            return self.recovery.progress(key, state)

        if self.project.candidate_runner is not True:
            return save(next_action='stop', stop_reason='candidate_runner_unavailable')
        from tools.claim_issue import locked, resume_or_claim, verify_owned_claim
        from tools.engineering_resume import resume_engineering
        from tools.cycle_publication import publish_cycle
        from tools.cycle_closeout import IssueCloseout
        from tools.cycle_next import NextWork

        project = self.project
        stage = 'admission'
        try:
            checks = self.policy.get('required_checks')
            if (type(self.policy.get('merge')) is not bool or not isinstance(checks, list) or not checks
                    or any(not isinstance(name, str) or not name.strip() for name in checks)
                    or len(set(checks)) != len(checks) or type(self.policy.get('budget')) is not int
                    or type(self.policy.get('allow_partial', False)) is not bool):
                return save(next_action='stop', stop_reason='invalid_policy', failure_stage=stage)
            binding = json.loads(canonical(dict(name=self.name, profile=self.profile, revision=self.revision,
                policy=self.policy, owner=self.owner, skill_profile=project.role.profile_digest,
                bundle=sha256((Path(project.role.bundle) / 'manifest.json').read_bytes()).hexdigest(),
                publisher=repr(project.draft.profile))))
            with locked(self.execution_state):
                state = self.recovery.progress(key) or {}
                if state.get('binding', binding) != binding:
                    return save(next_action='stop', stop_reason='profile_binding_changed', approvals=None)
                save(binding=binding)
                if state.get('next_action') == 'no_work' and 'claim' not in state:
                    return state
                if type(self.policy.get('budget')) is not int or self.policy['budget'] <= 0:
                    return save(next_action='stop', stop_reason='budget_exhausted')
                project.role.validate(project.tools)
                stage = 'claim'
                if 'claim' not in state:
                    if not project.authorize('claim', None):
                        return save(next_action='stop', stop_reason='claim_not_authorized')
                    save(claim_started=True, next_action='claim')
                    def post(*args):
                        if (self.policy != binding['policy'] or self.profile != binding['profile']
                                or not project.authorize('claim', None)):
                            raise PermissionError('claim_not_authorized')
                        return self.post(*args)
                    claim = resume_or_claim(self.name, run, profile=self.profile,
                        github=self.github, post=post, approved_repo=self.profile['repo'],
                        owner=self.owner, state=self.claim_state)
                    if claim['status'] == 'no_work':
                        return save(next_action='no_work', stop_reason='queue_empty')
                    if claim['status'] not in ('claimed', 'verified_only'):
                        return save(next_action='stop', stop_reason='claim_unconfirmed', claim_result=claim)
                    claim = {name: claim[name] for name in ('repo', 'number', 'run_id', 'owner', 'claim_id')}
                    verify_owned_claim(claim, self.github)
                    save(claim=claim)
                claim = state['claim']

                def authorize(phase):
                    verify_owned_claim(claim, self.github)
                    if (self.policy != binding['policy'] or self.profile != binding['profile']
                            or self.revision != binding['revision']
                            or 'goal' in state and project.goal(claim) != state['goal']
                            or not project.authorize(phase, claim)):
                        raise PermissionError('authorization_revoked')
                    return True

                stage = 'engineering'
                goal = json.loads(canonical(project.goal(claim)))
                if (goal['repository'] != claim['repo'] or goal['issue_number'] != claim['number']
                        or state.get('goal', goal) != goal):
                    return save(next_action='stop', stop_reason='goal_changed', approvals=None)
                save(goal=goal)
                authorize('engineering')
                project.role.validate(project.tools)
                if 'engineering' not in state:
                    self.recovery.save(run, goal, project.baseline, {}, 'engineering')

                    def snapshot():
                        observed = project.snapshot()
                        self.recovery.save(run + ':candidate:' + observed['tree'], goal,
                            project.files(), {}, 'engineering')
                        return observed

                    from langchain_core.tools import StructuredTool
                    def guard(tool):
                        def invoke(**arguments):
                            authorize('engineering')
                            return tool.invoke(arguments)
                        return StructuredTool.from_function(invoke, name=tool.name,
                            description=tool.description, args_schema=tool.get_input_schema())
                    tools = [guard(tool) for tool in project.tools]

                    def check():
                        authorize('engineering')
                        return project.check()

                    class Role:
                        def __getattr__(self, name):
                            return getattr(project.role, name)

                        def execute(self, *args):
                            authorize('engineering')
                            return project.role.execute(*args)

                    engineering = resume_engineering(self.recovery, run, Role(), goal,
                        tools, snapshot, check, profile_revision=self.revision)
                    checkpoint = self.recovery.progress('engineering:' + run)
                    save(engineering=engineering, engineering_checkpoint=checkpoint,
                         counters={name: record['status'] for name, record in checkpoint['records'].items()})
                engineering = state['engineering']
                if engineering['next_action'] != 'publish':
                    return save(next_action='stop', stop_reason=engineering['stop_reason'])
                if project.snapshot() != {k: engineering[k] for k in ('head', 'tree')}:
                    return save(next_action='stop', stop_reason='candidate_changed', approvals=None)
                stage = 'publication'
                if 'publication' not in state:
                    def publication_authorize(*args):
                        if project.snapshot() != {k: engineering[k] for k in ('head', 'tree')}:
                            raise PermissionError('candidate_changed')
                        return authorize('publish')
                    files = project.files()
                    if not self.recovery.validate(run + ':candidate:' + engineering['tree'], goal, files):
                        return save(next_action='stop', stop_reason='candidate_changed', approvals=None)
                    draft = replace(project.draft, prepared=dict(data=files[project.draft.profile.source],
                        evidence=engineering['checks'][-1]['evidence'], tree=engineering['tree'],
                        body=engineering['pr_body']))
                    cycle = dict(run_id=run, repository=claim['repo'], issue_number=claim['number'],
                                 goal_digest=fingerprint(goal))
                    result = publish_cycle(cycle, self.recovery, draft, claim, goal, publication_authorize)
                    if result['next_action'] != 'review':
                        return save(next_action=result['next_action'], stop_reason=result['stop_reason'],
                                    publication_attempt=result)
                    save(publication=result)
                report = state['publication']['external_effects'][0]
                expected = dict(repository=claim['repo'], issue_number=claim['number'],
                    pr=int(report['pr'].rsplit('/', 1)[1]), head=report['head'], base=self.profile['base'],
                    goal=fingerprint(goal), tree=engineering['tree'])
                save(expected=expected)
                stage = 'review'
                merged = self.recovery.progress(run + ':merge')
                if merged is None:
                    authorize('review')
                    observation = project.review(expected)
                    save(approvals=observation)
                    if not review_ready(expected, observation, self.policy['required_checks']):
                        return save(next_action='wait_review', stop_reason='review_not_ready', approvals=None)
                    if self.policy.get('merge') is not True:
                        return save(next_action='wait_merge', stop_reason='merge_not_authorized')

                def merge_authorize(bound):
                    authorize('merge')
                    return (bound == expected and self.policy.get('merge') is True
                            and review_ready(expected, project.review(expected), self.policy['required_checks']))

                # Criteria evidence is evaluated only after exact-main-SHA CI.
                controller = self
                class Closeout:
                    def finish(self, recovery, identity, progress):
                        authorize('closeout')
                        closeout = IssueCloseout(goal, project.evidence(progress['merge_commit']),
                            project.issue_remote, lambda: authorize('closeout'))
                        return closeout.finish(recovery, identity, progress)

                next_work = NextWork(lambda: select([controller.name], {controller.name: controller.profile},
                    controller.github), project.receiver, lambda: authorize('next'),
                    allow_partial=self.policy.get('allow_partial', False))
                stage = 'completion'
                completion = finish_cycle(self.recovery, run, expected, project.remote, merge_authorize, [],
                    budget=self.policy['budget'], ci=project.ci, closeout=Closeout(), next_work=next_work)
                return save(completion=completion, next_action=completion['next_action'],
                            stop_reason=completion.get('stop_reason'))
        except PermissionError:
            return save(next_action='stop', stop_reason='authorization_revoked', failure_stage=stage)
        except Diagnostic:
            return save(next_action='stop', stop_reason='claim_observation_failed', failure_stage=stage)
        except OSError:
            return save(next_action='stop', stop_reason='profile_io_failed', failure_stage=stage)
        except (ValueError, KeyError, TypeError):
            return save(next_action='stop', stop_reason='profile_validation_failed', failure_stage=stage)


def profile_agent(controller, model, checkpointer):
    """Native lead with full state; children execute admitted engineering skills."""
    from deerflow.agents.factory import create_deerflow_agent
    from langchain.agents.middleware import AgentMiddleware, hook_config
    from tools.deerflow_cycle_state import CycleState

    class Profile(AgentMiddleware):
        state_schema = CycleState

        @hook_config(can_jump_to=['end'])
        def before_model(self, state, runtime):
            progress = state['cycle']
            result = controller.run(progress['run_id'])
            return dict(jump_to='end', cycle=progress | dict(profile=result,
                next_action=result['next_action'], stop_reason=result.get('stop_reason')))

    return create_deerflow_agent(model, tools=[], middleware=[Profile()],
                                state_schema=CycleState, checkpointer=checkpointer)
