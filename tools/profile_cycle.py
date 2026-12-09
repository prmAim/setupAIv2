"""Operator-owned profile controller. Imports never construct live adapters."""
import json
import re
import tempfile
from pathlib import Path

from tools.deerflow_skills import bundle_digest
from tools.cycle_recovery import canonical, fingerprint, finish_cycle, review_ready, checks_ready
from tools.orbita_pilot_worker import PilotWindow, PilotStop
from tools.project_gate import tree_id
from tools.select_issue import Diagnostic, select
from tools.orbita_operator_queue import ScopeStop


class CandidateTreeChanged(ValueError):
    pass


class ProfileCycle:
    def __init__(self, recovery, name, profile, *, revision, policy, owner,
                 github, post, claim_state, execution_state, project):
        self.recovery, self.name, self.profile = recovery, name, profile
        self.revision, self.policy, self.owner = revision, policy, owner
        self.github, self.post = github, post
        self.claim_state, self.execution_state = claim_state, execution_state
        self.project = project

    def run(self, run, *, task=None):
        from tools.claim_issue import locked
        try:
            with locked(self.execution_state):
                return self._run_locked(run, task=task)
        except Diagnostic:
            # A contender must not replace the active owner's checkpoint.
            return dict(next_action='stop', stop_reason='execution_busy')

    def _run_locked(self, run, *, task=None):
        if not isinstance(run, str) or not re.fullmatch('[a-f0-9]{32}', run):
            raise ValueError('invalid_run')
        key = 'profile:' + run
        state = self.recovery.progress(key) or {}
        if 'owner_notice' in state or state.get('stop_reason') in ('github_review_required', 'candidate_requires_it_review'):
            return state

        def save(**changes):
            if 'owner_notice' in state:
                return self.recovery.progress(key)
            state.update(changes)
            return self.recovery.progress(key, state)

        def wait_for_owner(repo, number, comment_id):
            return save(next_action='wait_human', stop_reason='foreign_issue_comment',
                        approvals=None, owner_notice=dict(comment_id=comment_id,
                        url=f'https://github.com/{repo}/issues/{number}#issuecomment-{comment_id}'))

        from tools.orbita_project import OrbitaProject, UnavailableOrbitaProject
        from tools.operator_project import OperatorProject
        if isinstance(self.project, UnavailableOrbitaProject):
            return save(next_action='stop', stop_reason=self.project.reason, failure_stage='admission', approvals=None)
        if getattr(self.project, 'candidate_runner', False) is not True:
            return save(next_action='stop', stop_reason='candidate_runner_unavailable')
        from tools.claim_issue import ForeignComment, resume_or_claim, verify_owned_claim
        from tools.engineering_resume import resume_engineering
        from tools.cycle_publication import publish_cycle
        from tools.cycle_closeout import IssueCloseout
        from tools.cycle_next import NextWork

        project = self.project
        pilot = isinstance(project, OrbitaProject)
        operator = isinstance(project, OperatorProject)
        owner_patch = project.owner_patch if pilot else None
        engineering_run = run if owner_patch is None else run + ':owner-patch-88'
        window = None
        stage = 'admission'

        def identity(repo, number):
            repository = self.github(['--method', 'GET', f'repos/{repo}'])
            issue = self.github(['--method', 'GET', f'repos/{repo}/issues/{number}'])
            if (repository['full_name'] != repo or type(repository['id']) is not int
                    or repository['id'] <= 0 or issue['number'] != number or 'pull_request' in issue
                    or issue['repository_url'] != f'https://api.github.com/repos/{repo}'
                    or not isinstance(issue['node_id'], str) or not issue['node_id']):
                raise Diagnostic('invalid repository or issue identity')
            if operator and fingerprint(issue['body']) != project.body_digest:
                return None
            return dict(repository_id=repository['id'], issue_node_id=issue['node_id'])

        def pilot_target_matches(observed):
            repo = task['repository']
            if observed != project.identity:
                return False
            ref = self.github(['--method', 'GET', f'repos/{repo}/git/ref/heads/main'])
            commit = self.github(['--method', 'GET', f'repos/{repo}/git/commits/{self.revision}'])
            return (commit['sha'] == self.revision and commit['tree']['sha'] == project.draft.profile.project_tree
                    and ref.get('ref') == 'refs/heads/main'
                    and ref['object']['type'] == 'commit' and ref['object']['sha'] == self.revision)

        try:
            if pilot:
                window = PilotWindow.for_controller(self.recovery, run)
            elif getattr(project, 'queue_window', None) is not None:
                from tools.orbita_queue_window import QueueWindow
                window = project.queue_window
                if (not isinstance(window, QueueWindow) or window.run != run
                        or window.recovery.path != self.recovery.path
                        or window.repository != self.profile['repo']):
                    raise PilotStop('queue_window_changed')
                window.start()
                if task is None and window.number == 20:
                    task = window.expected_task()
                if task != window.expected_task():
                    raise PilotStop('queue_task_changed')
            if task is not None and (not isinstance(task, dict) or task.get('run_id') != run
                    or task.get('repository') != self.profile['repo'] or task.get('ready') is not True
                    or type(task.get('issue_number')) is not int or task['issue_number'] <= 0):
                return save(next_action='stop', stop_reason='invalid_next_task')
            task = json.loads(canonical(task))
            checks = self.policy.get('required_checks')
            requirements = getattr(project, 'requirements', None) or {}
            if (not isinstance(requirements, dict) or any(not isinstance(k, str) or not k.strip()
                    or not isinstance(v, str) or not v.strip() for k, v in requirements.items())):
                return save(next_action='stop', stop_reason='invalid_requirements', failure_stage=stage)
            if (type(self.policy.get('merge')) is not bool or not isinstance(checks, list) or not checks
                    or any(not isinstance(name, str) or not name.strip() for name in checks)
                    or len(set(checks)) != len(checks) or type(self.policy.get('budget')) is not int
                    or type(self.policy.get('allow_partial', False)) is not bool):
                return save(next_action='stop', stop_reason='invalid_policy', failure_stage=stage)
            from tools.draft_orbita import OrbitaProfile
            if operator or self.profile['repo'] == OrbitaProfile.repo or isinstance(project.draft.profile, OrbitaProfile):
                if not operator:
                    return save(next_action='stop', stop_reason='orbita_admission_required', failure_stage=stage)
                refusal = project.admit(self, task, state.get('claim'))
                if refusal:
                    return save(next_action='stop', stop_reason=refusal, failure_stage=stage, approvals=None)
            binding = json.loads(canonical(dict(schema=1, name=self.name, profile=self.profile, revision=self.revision,
                policy=self.policy, owner=self.owner, skill_profile=project.role.profile_digest,
                requirements=requirements,
                task=task,
                bundle=bundle_digest(project.role.bundle),
                publisher=repr(project.draft.profile))))
            if operator:
                binding['orbita_approval'] = project.approval
            if window and not pilot:
                binding['queue_budget'] = window.binding
            state = self.recovery.progress(key) or {}
            if state.get('binding', binding) != binding:
                return save(next_action='stop', stop_reason='profile_binding_changed', approvals=None)
            save(binding=binding, failure_stage=None)
            if state.get('next_action') == 'no_work' and 'claim' not in state:
                return state
            if type(self.policy.get('budget')) is not int or self.policy['budget'] <= 0:
                return save(next_action='stop', stop_reason='budget_exhausted')
            project.role.validate(project.tools)
            baseline = dict(project.baseline)
            modes = getattr(project, 'file_modes', None)
            if modes is not None:
                if not isinstance(modes, dict) or modes.keys() != baseline.keys():
                    return save(next_action='stop', stop_reason='baseline_tree_changed')
                modes = modes.copy()
            if (any(type(data) is not bytes for data in baseline.values())
                    or tree_id(baseline, modes) != project.draft.profile.project_tree):
                return save(next_action='stop', stop_reason='baseline_tree_changed')
            if operator and 'claim' not in state:
                if (project.files() != baseline or project.snapshot() != dict(head=self.revision, tree=project.draft.profile.project_tree)):
                    return save(next_action='stop', stop_reason='baseline_tree_changed', failure_stage=stage)
                if not pilot_target_matches(identity(task['repository'], task['issue_number'])):
                    return save(next_action='stop', stop_reason='orbita_identity_changed', failure_stage=stage)
            stage = 'claim'
            if 'claim' not in state:
                if not project.authorize('claim', None):
                    return save(next_action='stop', stop_reason='claim_not_authorized')
                save(claim_started=True, next_action='claim')
                packet_issue = project.packet_issue if operator else None

                def post(*args):
                    if (self.policy != binding['policy'] or self.profile != binding['profile']
                            or task is not None and args[:2] != (task['repository'], task['issue_number'])
                            or not project.authorize('claim', None)):
                        raise PermissionError('claim_not_authorized')
                    observed = identity(args[0], args[1])
                    if operator and (not pilot_target_matches(observed) or project.admit(self, task, None)):
                        raise PermissionError('orbita_scope_changed')
                    save(issue_identity=observed)
                    if packet_issue is not None:
                        packet_issue.read(self.github, self.profile, self.owner)
                    if window:
                        window.remaining()
                    return self.post(*args)
                claim = resume_or_claim(self.name, run, profile=self.profile,
                    github=self.github, post=post, approved_repo=self.profile['repo'],
                    owner=self.owner, state=self.claim_state,
                    expected_number=task['issue_number'] if task else None,
                    packet_issue=packet_issue)
                if claim['status'] == 'no_work':
                    return save(next_action='no_work', stop_reason='queue_empty')
                if claim['status'] == 'foreign_comment':
                    return wait_for_owner(claim['repo'], claim['number'], claim['comment_id'])
                if claim['status'] == 'packet_issue_rejected':
                    return save(next_action='stop', stop_reason=claim['reason'], claim_result=claim)
                if claim['status'] not in ('claimed', 'verified_only'):
                    reason = 'next_task_changed' if claim.get('reason') == 'next_task_changed' else 'claim_unconfirmed'
                    return save(next_action='stop', stop_reason=reason, claim_result=claim)
                claim = {name: claim[name] for name in ('repo', 'number', 'run_id', 'owner', 'claim_id')}
                save(claim=claim)
            claim = state['claim']
            if window and not pilot:
                window.verify_claim(claim)

            def verify_discussion():
                if 'owner_notice' in state:
                    raise PermissionError('owner_decision_required')
                if operator and state.get('issue_identity') != project.identity:
                    raise Diagnostic('claim identity differs from approval')
                if state.get('issue_identity') != identity(claim['repo'], claim['number']):
                    raise Diagnostic('issue identity changed or missing')
                try:
                    verify_owned_claim(claim, self.github)
                except ForeignComment as error:
                    wait_for_owner(claim['repo'], claim['number'], error.comment_id)
                    raise PermissionError('owner_decision_required') from None

            def verify_claim_profile():
                factory = getattr(project, 'claim_profile', None)
                receipt = json.loads(canonical(factory(claim))) if factory else None
                if state.get('claim_profile', receipt) != receipt:
                    raise ValueError('claim_profile_changed')
                return receipt

            def authorize(phase):
                verify_discussion()
                verify_claim_profile()
                if (operator and project.scope(self.profile, self.policy, self.owner, self.revision) != binding['orbita_approval']
                        or self.policy != binding['policy'] or self.profile != binding['profile']
                        or self.revision != binding['revision']
                        or (getattr(project, 'requirements', None) or {}) != binding['requirements']
                        or 'goal' in state and project.goal(claim) != state['goal']
                        or not project.authorize(phase, claim)):
                    raise PermissionError('authorization_revoked')
                if window:
                    window.remaining()
                return True

            stage = 'engineering'
            verify_discussion()
            save(claim_profile=verify_claim_profile())
            goal = json.loads(canonical(project.goal(claim)))
            if (goal['repository'] != claim['repo'] or goal['issue_number'] != claim['number']
                    or state.get('goal', goal) != goal):
                return save(next_action='stop', stop_reason='goal_changed', approvals=None)
            save(goal=goal)
            if getattr(project, 'no_changes', False) is True:
                from tools.profile_cycle_no_changes import finish_unchanged
                stage = 'completion'
                return finish_unchanged(self, run, state, claim, goal, baseline, modes, authorize, save)
            authorize('engineering')
            project.role.validate(project.tools)
            self.recovery.save(run, goal, baseline, {}, 'engineering', modes=modes)
            workspace = getattr(project, 'workspace', None)
            if workspace is not None and not Path(workspace).exists():
                checkpoint = self.recovery.progress('engineering:' + run) or {}
                candidate = checkpoint.get('candidate')
                package = run + ':candidate:' + candidate['tree'] if candidate else run
                workspace = Path(workspace)
                with tempfile.TemporaryDirectory(prefix='.profile-restore-', dir=workspace.parent) as staging:
                    candidate_path = Path(staging) / 'candidate'
                    self.recovery.restore(package, candidate_path)
                    candidate_path.rename(workspace)
            if 'engineering' not in state or state['engineering']['next_action'] == 'wait_human':

                def snapshot():
                    observed = project.snapshot()
                    files = dict(project.files())
                    if ((modes is not None and files.keys() != modes.keys())
                            or tree_id(files, modes) != observed['tree']):
                        raise CandidateTreeChanged
                    self.recovery.save(run + ':candidate:' + observed['tree'], goal,
                        files, {}, 'engineering', modes=modes)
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
                    return project.check(deadline=window.runner_deadline()) if window else project.check()

                class Role:
                    def __getattr__(self, name):
                        return getattr(project.role, name)

                    def execute(self, *args):
                        authorize('engineering')
                        if window and not pilot:
                            window.before_role(args[0])
                        result = project.role.execute(*args)
                        if window:
                            window.remaining()
                        return result

                if getattr(project, 'before_it', False):
                    from tools.orbita_pair_candidate import prepare_candidate
                    candidate = prepare_candidate(self.recovery, run, Role(), goal, tools, snapshot,
                                                  state['claim_profile'], project.corrections)
                    authorize('engineering')
                    return save(next_action='candidate_prepared', stop_reason=None, candidate=candidate)

                engineering = resume_engineering(self.recovery, engineering_run, Role(), goal,
                    tools, snapshot, check, profile_revision=self.revision,
                    requirements=getattr(project, 'requirements', None), owner_patch=owner_patch,
                    max_repairs=project.max_repairs if pilot else window.max_repairs if window else 3)
                checkpoint = self.recovery.progress('engineering:' + engineering_run)
                save(engineering=engineering, engineering_checkpoint=checkpoint,
                     counters={name: record['status'] for name, record in checkpoint['records'].items()})
            engineering = state['engineering']
            if engineering['next_action'] != 'publish':
                return save(next_action=engineering['next_action'], stop_reason=engineering['stop_reason'])
            if project.snapshot() != {k: engineering[k] for k in ('head', 'tree')}:
                return save(next_action='stop', stop_reason='candidate_changed', approvals=None)
            if getattr(project, 'candidate_only', False) is True:
                files = dict(project.files())
                if not self.recovery.validate(run + ':candidate:' + engineering['tree'], goal, files, modes=modes):
                    return save(next_action='stop', stop_reason='candidate_changed', approvals=None)
                return save(next_action='candidate_prepared', stop_reason=None,
                            candidate={k: engineering[k] for k in ('head', 'tree')})
            stage = 'publication'
            if 'publication' not in state:
                def publication_authorize(*args):
                    if project.snapshot() != {k: engineering[k] for k in ('head', 'tree')}:
                        raise PermissionError('candidate_changed')
                    authorize('publish')
                    if window and args and args[0] is not None:
                        window.begin_ci('pr', args[0][2])
                    return True
                files = dict(project.files())
                if not self.recovery.validate(run + ':candidate:' + engineering['tree'], goal, files, modes=modes):
                    return save(next_action='stop', stop_reason='candidate_changed', approvals=None)
                draft = project.draft.with_candidate(baseline, files, modes, engineering,
                    full_run=getattr(project, 'full_runner_evidence', None))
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
            gate = None
            if pilot and project.published_pr is not None:
                from tools.orbita_pr_gate import OrbitaMergeGate
                gate = OrbitaMergeGate(project, self.recovery, run, expected, goal, authorize)

            def ready(row):
                if gate:
                    return row['ci_passed'] and row['github_gate'] == 'ready'
                return review_ready(expected, row, self.policy['required_checks'])

            def review():
                if gate:
                    return window.observe('pr', expected['head'], gate.review, lambda row: row['ci_passed'])
                if not window:
                    return project.review(expected)
                return window.observe('pr', expected['head'], lambda: project.review(expected),
                    lambda row: checks_ready(expected['head'], row.get('checks', []), self.policy['required_checks']))

            stage = 'review'
            merged = self.recovery.progress(run + ':merge')
            pending_merge = self.recovery.effect_reserved(run + ':merge', fingerprint(expected))
            if merged is None and not pending_merge:
                authorize('review')
                observation = review()
                save(approvals=observation)
                if not ready(observation):
                    return save(next_action='wait_review', stop_reason='review_not_ready', approvals=None)
                if self.policy.get('merge') is not True:
                    return save(next_action='wait_merge', stop_reason='merge_not_authorized')

            def merge_authorize(bound):
                authorize('merge')
                if (bound != expected or self.policy.get('merge') is not True
                        or not ready(review())):
                    return False
                if gate:
                    authorize('merge')
                return True

            remote_for_merge = gate or project.remote
            merge_remote = remote_for_merge
            if window:
                class TimedMerge:
                    def observe(self, bound):
                        return remote_for_merge.observe(bound)

                    def merge(self, bound):
                        window.begin_ci('main')
                        return remote_for_merge.merge(bound)
                merge_remote = TimedMerge()

            # Criteria evidence is evaluated only after exact-main-SHA CI.
            controller = self
            class Closeout:
                def finish(self, recovery, identity, progress):
                    factory = getattr(project, 'issue_remote_for_claim', None)
                    if pilot:
                        authorize('closeout')
                    remote = (factory(claim, goal, state['issue_identity'], recovery)
                              if factory is not None else project.issue_remote)
                    closeout = IssueCloseout(goal, project.evidence(progress['merge_commit']),
                        remote, lambda: authorize('closeout') and
                        ci.observe(progress['merge_commit'], expected['base']) == progress['main_ci'],
                        owner=controller.owner)
                    try:
                        return closeout.finish(recovery, identity, progress)
                    except ForeignComment as error:
                        wait_for_owner(claim['repo'], claim['number'], error.comment_id)
                        raise PermissionError('owner_decision_required') from None

            ci = project.ci
            if window and ci is not None:
                from tools.cycle_ci import TimedCI
                ci = TimedCI(ci, window)
            def select_next():
                selected = select([controller.name], {controller.name: controller.profile}, controller.github)
                return window.selection(selected) if window and not pilot else selected
            next_work = None if pilot or getattr(project, 'next_enabled', True) is False else NextWork(select_next, project.receiver, lambda: authorize('next'),
                allow_partial=self.policy.get('allow_partial', False))
            stage = 'completion'
            completion = finish_cycle(self.recovery, run, expected, merge_remote, merge_authorize, [],
                budget=self.policy['budget'], ci=ci, closeout=Closeout(), next_work=next_work)
            if getattr(project, 'stop_on_completion_refusal', False):
                save(completion=completion)
                if completion['next_action'] == 'stop':
                    window.stop(completion.get('stop_reason') or 'queue_completion_unconfirmed')
                if (completion['next_action'] == 'closeout_confirmed'
                        and not completion['closeout']['complete']):
                    window.stop('queue_criteria_incomplete')
            return save(completion=completion, next_action=completion['next_action'],
                        stop_reason=completion.get('stop_reason'))
        except PilotStop as error:
            return save(next_action='stop', stop_reason=str(error), failure_stage=stage, approvals=None)
        except ScopeStop as error:
            return save(next_action='stop', stop_reason=str(error), failure_stage=stage, approvals=None)
        except CandidateTreeChanged:
            return save(next_action='stop', stop_reason='candidate_changed', failure_stage=stage, approvals=None)
        except PermissionError:
            return save(next_action='stop', stop_reason='authorization_revoked', failure_stage=stage)
        except Diagnostic:
            return save(next_action='stop', stop_reason='claim_observation_failed', failure_stage=stage)
        except OSError:
            return save(next_action='stop', stop_reason='profile_io_failed', failure_stage=stage)
        except (ValueError, KeyError, TypeError):
            checkpoint_run = run + ':before-it' if getattr(project, 'before_it', False) else engineering_run
            checkpoint = self.recovery.progress('engineering:' + checkpoint_run) if stage == 'engineering' else None
            reason = (checkpoint or {}).get('stop_reason')
            if reason not in {'phase_unconfirmed', 'candidate_changed', 'binding_changed',
                              'phase_binding_changed', 'skill_admission_revoked', 'repair_budget_exhausted',
                              'correction_binding_changed', 'criteria_plan_incomplete'}:
                reason = 'profile_validation_failed'
            return save(next_action='stop', stop_reason=reason, failure_stage=stage,
                        **(dict(engineering_checkpoint=checkpoint) if checkpoint else {}))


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
            result = controller.run(progress['run_id'], task=progress.get('task'))
            return dict(jump_to='end', cycle=progress | dict(profile=result,
                next_action=result['next_action'], stop_reason=result.get('stop_reason')))

    return create_deerflow_agent(model, tools=[], middleware=[Profile()],
                                state_schema=CycleState, checkpointer=checkpointer)
