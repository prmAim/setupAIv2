"""Composition of the disabled pair's candidate stage from trusted IO ports.

This module never creates credentials, model clients, GitHub clients or Docker
processes. The offline launcher supplies synthetic transports only.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path

from tools.cycle_recovery import Recovery, canonical, fingerprint, result_review_ready, completion_ready, completion_sha
from tools.deerflow_skills import bundle_digest
from tools.draft import Draft
from tools.operator_project import OperatorProject
from tools.orbita_operator_candidate import QueueCandidate
from tools.orbita_operator_it_policy import candidate_binding, check_candidate
from tools.orbita_operator_packet import validate, task_for
from tools.orbita_operator_queue import ScopeStop, claim_profile, confirmed_predecessor
from tools.orbita_queue_window import QueueWindow
from tools.profile_cycle import ProfileCycle
from tools.project_gate import tree_id


@dataclass(frozen=True)
class QueueProfile:
    repo: str
    base: str
    revision: str
    project_tree: str
    image: str


def task_base(packet, task, recovery):
    """Resolve only a completed predecessor and its confirmed run assignment."""
    if task['issue'] == 20:
        return packet['initial_revision'], packet['initial_tree']
    previous = confirmed_predecessor(recovery, packet['repository'], task['predecessor'], task['run'])
    return completion_sha(previous), previous['binding']['expected']['tree']


@dataclass(frozen=True)
class QueueProject(OperatorProject):
    packet: dict | None = None
    queue_window: object = None
    bind_claim: object = None
    candidate_only: bool = True
    receiver: object = None
    next_enabled: bool = False
    stop_on_completion_refusal = True
    evidence_matrix: tuple = ()
    no_changes: bool = False
    before_it: bool = False
    corrections: tuple = ()

    def claim_profile(self, claim):
        return self.bind_claim(claim)

    def scope(self, selection, policy, owner, revision):
        validate(self.packet)
        return fingerprint(dict(packet=self.packet, candidate_only=self.candidate_only,
            **(dict(before_it=True) if self.before_it else {}), selection=selection, policy=policy,
            owner=owner, revision=revision, goal=self.target, body=self.body_digest,
            identity=self.identity, baseline=tree_id(self.baseline, self.file_modes),
            modes=self.file_modes, skills=self.role.profile_digest, bundle=bundle_digest(self.role.bundle),
            models=[model.model_dump(mode='json') for model in self.role.app_config.models],
            retry_max_attempts=self.role.app_config.llm_call.retry_max_attempts,
            evidence_matrix=self.evidence_matrix, no_changes=self.no_changes, next_enabled=self.next_enabled))

    def admit(self, cycle, task, claim):
        packet = self.packet
        try:
            validate(packet)
        except ScopeStop:
            self.queue_window.stop('queue_adapter_binding_changed')
        revision, tree = task_base(packet, task_for(packet, self.queue_window.number), cycle.recovery)
        if (task != self.queue_window.expected_task() or cycle.revision != revision
                or cycle.profile['repo'] != packet['repository'] or cycle.owner != packet['owner']
                or self.draft.profile.project_tree != tree
                or tree_id(self.baseline, self.file_modes) != tree
                or bundle_digest(self.role.bundle) != packet['skills_bundle']
                or self.scope(cycle.profile, cycle.policy, cycle.owner, cycle.revision) != self.approval):
            self.queue_window.stop('queue_adapter_binding_changed')
        saved = cycle.recovery.initial_progress('queue-adapter:' + self.queue_window.run,
                                                dict(approval=self.approval))
        if saved != dict(approval=self.approval):
            self.queue_window.stop('queue_adapter_binding_changed')
        return None


def assemble_queue_candidate(packet, *, state, baseline, modes, goal, issue_body, role,
                             github, post, runner, parent_date, completion=None, before_it=False, recovery=None,
                             permission=None, corrections=()):
    """Build one claim-bound task; a second task requires confirmed handoff."""
    from langchain_core.tools import tool
    packet, goal = json.loads(canonical([packet, goal]))
    validate(packet)
    task = task_for(packet, goal.get('issue_number'))
    if (task is None or goal.get('repository') != packet['repository']
            or not isinstance(goal.get('criteria'), list) or not goal['criteria']
            or sha256(issue_body.encode()).hexdigest() != task['body_sha256']
            or set(baseline) != set(modes)
            or any(modes.get(path) != '100644' for path in task['profile']['writable_files'])
            or bundle_digest(role.bundle) != packet['skills_bundle']
            or not all(callable(port) for port in (github, post, runner))):
        raise ScopeStop('queue_adapter_inputs_changed')
    base, file_modes = dict(baseline), dict(modes)
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    recovery = recovery or Recovery(state / 'controller.sqlite')
    from tools.orbita_queue_recovery import verify_saved_bindings
    verify_saved_bindings(recovery, packet)
    revision, tree = task_base(packet, task, recovery)
    if tree_id(baseline, modes) != tree:
        raise ScopeStop('queue_adapter_inputs_changed')
    run = task['run']
    window = QueueWindow(recovery, packet, run, repository=packet['repository'])
    profile = QueueProfile(packet['repository'], 'main', revision, tree, packet['runner_image'])
    selection = dict(version=2, repo=packet['repository'], base='main', order='number_ascending',
                     trusted_user_ids=[packet['owner']], required_skills=[], required_mcp=[])
    policy = dict(merge=False, budget=1, required_checks=['targeted', 'full'])
    rows = ()
    if completion is not None:
        from tools.orbita_queue_evidence import matrix
        from tools.orbita_queue_publication import QueuePublicationProfile
        rows = tuple(matrix(task['issue']))
        if goal['criteria'] != [row['criterion'] for row in rows]:
            raise ScopeStop('queue_criteria_changed')
        profile = QueuePublicationProfile(profile.revision, profile.project_tree, canonical(packet), profile.image,
                                           task['issue'])
        policy['merge'] = True
    current = {}

    def bind_claim(claim):
        bound = claim_profile(recovery, claim, repository=packet['repository'],
                              revision=revision, tree=tree, predecessor=task['predecessor'])
        if claim['number'] != task['issue'] or claim['run_id'] != run or claim['owner'] != packet['owner']:
            raise ScopeStop('queue_task_changed')
        candidate = QueueCandidate(packet, bound, base, file_modes, recovery, goal, parent_date)
        current.update(candidate=candidate, bound=bound)
        return bound

    def files():
        return current['candidate'].files() if current else dict(base)

    def snapshot():
        return current['candidate'].snapshot() if current else dict(head=profile.revision, tree=profile.project_tree)

    @tool
    def read_candidate(paths: list[str] | None = None) -> str:
        """Read selected pinned source files and verified requirements; omit paths to list the tree."""
        if not current:
            raise ScopeStop('queue_checkpoint_claim_required')
        return current['candidate'].tools()[0].invoke(dict(paths=paths))

    @tool
    def write_candidate(edits: dict[str, str]) -> str:
        """Atomically replace UTF-8 contents of existing files within the current claim."""
        if not current:
            raise ScopeStop('queue_checkpoint_claim_required')
        return current['candidate'].tools()[1].invoke(dict(edits=edits))

    def check(*, deadline):
        candidate = files()
        context = candidate_binding(packet, current['bound'], base, candidate, file_modes)
        result = check_candidate(context, candidate, file_modes, recovery, deadline=deadline,
                                 runner=runner, baseline_reproduction=context['tree'] == context['base_tree'])
        proof = dict(full=result | dict(context=context)) if completion is not None else result
        return snapshot() | dict(status='success' if result['status'] == 'passed' else 'failure',
                                 checks=['targeted', 'full'], evidence=proof)

    project = QueueProject(draft=Draft(profile, None, None, None, None, state / 'draft.sqlite'),
        baseline=base, file_modes=file_modes, role=role, tools=(read_candidate, write_candidate),
        files=files, snapshot=snapshot, check=check, review=None, remote=None, ci=None, evidence=None,
        issue_remote_for_claim=None, permission=permission or (lambda phase, *_: phase in ('claim', 'engineering')),
        target=goal, identity=dict(repository_id=packet['repository_id'], issue_node_id=task['node_id']),
        body_digest=fingerprint(issue_body), issue_snapshot=fingerprint([issue_body, goal]), approval='',
        verify_actor=None, packet=packet, queue_window=window, bind_claim=bind_claim, before_it=before_it,
        corrections=tuple(json.loads(canonical(list(corrections)))))
    if completion is not None:
        from tools.cycle_ci import MainCI
        from tools.orbita_queue_evidence import evaluate

        def evidence(sha):
            saved = recovery.progress('profile:' + run)
            expected = saved['expected']
            binding = dict(repository=packet['repository'], issue=task['issue'], head=expected['head'],
                tree=expected['tree'], criteria=fingerprint(rows))
            binding['main_sha' if project.no_changes else 'merge_sha'] = sha
            observations = completion['observations'](binding)
            history = completion['history'](binding)
            try:
                proof = evaluate(rows, binding, observations, history=history, files=files())
            except ScopeStop as error:
                window.stop(str(error))
            receipt = dict(binding=binding, matrix=list(rows), observations=observations, history=history, evidence=proof)
            if recovery.initial_progress('queue-evidence:' + run, receipt) != receipt:
                window.stop('queue_evidence_changed')
            # Review meaning and coverage only after mandatory adapter checks.
            # Give the reviewer a copy so its verdict cannot alter the proof.
            review_key = 'queue-result-review:' + run
            reviewed = recovery.progress(review_key)
            if reviewed is None:
                if not project.authorize('review', current['bound']['claim']):
                    window.stop('queue_result_review_permission_missing')
                if not recovery.reserve_effect(review_key, fingerprint(receipt)):
                    window.stop('queue_result_review_unconfirmed')
                reviewed = completion['review_result'](json.loads(canonical(receipt)))
                recovery.initial_progress(review_key, reviewed)
            if not result_review_ready(receipt, reviewed):
                window.stop('queue_result_review_unconfirmed')
            return proof

        project = replace(project, candidate_only=False, evidence_matrix=rows,
            receiver=completion['receiver'], next_enabled=completion['receiver'] is not None,
            no_changes=completion['no_changes'],
            draft=replace(project.draft, publisher=completion['publisher']),
            review=completion['review'], remote=completion['merge_remote'],
            ci=MainCI(packet['repository'], {int(k): v for k, v in packet['main_ci'].items()}, completion['ci_request']),
            evidence=evidence, issue_remote_for_claim=completion['issue_remote_for_claim'],
            permission=completion['permission'])
    project = replace(project, approval=project.scope(selection, policy, packet['owner'], profile.revision))
    for name in ('claims', 'execution'):
        (state / name).mkdir(exist_ok=True)
    return ProfileCycle(recovery, 'orbita', selection, revision=profile.revision, policy=policy,
        owner=packet['owner'], github=github, post=post, claim_state=state / 'claims',
        execution_state=state / 'execution', project=project)


def assemble_queue_completion(packet, *, publisher, review, merge_remote, ci_request,
                              observations, history, review_result, issue_remote_for_claim, permission,
                              no_changes=False, receiver=None, **candidate):
    """Either task of the sealed pair; trusted ports supply every external effect."""
    if type(no_changes) is not bool:
        raise ScopeStop('queue_completion_mode_invalid')
    return assemble_queue_candidate(packet, **candidate, completion=dict(publisher=publisher,
        review=review, merge_remote=merge_remote, ci_request=ci_request, observations=observations,
        history=history, review_result=review_result, no_changes=no_changes, receiver=receiver,
        issue_remote_for_claim=issue_remote_for_claim, permission=permission))


def execute_pair(first, build_second):
    """Execute the sealed pair; the factory supplies trusted ports, never a task choice."""
    packet, recovery = first.project.packet, first.recovery
    validate(packet)
    key = 'queue-pair:' + packet['tasks'][0]['run']
    results = []

    def report(status, reason=None):
        return recovery.progress(key, dict(status=status, reason=reason, packet=fingerprint(packet),
            skills_bundle=packet['skills_bundle'], results=results, night_enabled=False))

    try:
        from tools.orbita_queue_recovery import completed_task
        result = completed_task(first) or first.run(packet['tasks'][0]['run'])
        results.append(result)
        if result.get('next_action') != 'dispatched':
            return report('stopped', result.get('stop_reason') or 'queue_handoff_unconfirmed')
        second_task = packet['tasks'][1]
        revision, tree = task_base(packet, second_task, recovery)
        task = recovery.handoff(second_task['predecessor'])['task']
        files, modes = first.project.files(), first.project.file_modes
        if tree_id(files, modes) != tree:
            raise ScopeStop('queue_confirmed_tree_changed')
        second = build_second(task, revision, dict(files), dict(modes))
        if (second.recovery.path != recovery.path or second.project.packet != packet
                or second.project.queue_window.run != second_task['run']
                or second.revision != revision or second.project.next_enabled):
            raise ScopeStop('queue_second_adapter_changed')
        result = completed_task(second) or second.run(task['run_id'], task=task)
        results.append(result)
        completion = result.get('completion', {})
        if (result.get('next_action') != 'closeout_confirmed' or not completion_ready(completion)
                or not completion['closeout']['complete']):
            return report('stopped', result.get('stop_reason') or 'queue_second_unconfirmed')
        return report('completed')
    except ScopeStop as error:
        return report('stopped', str(error))
