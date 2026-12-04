"""Durable engineering phases in the existing controller Recovery store.

The caller holds the existing execution claim lock. State is progress, never
permission. No live adapters or credentials are constructed here.
"""
import json
from threading import RLock

from tools.deerflow_skills import bundle_digest
from tools.deerflow_engineering import CodexRequestDeadline
from tools.cycle_recovery import canonical, fingerprint


class EngineeringCheckpoint:
    def __init__(self, recovery, run, binding):
        self.recovery = recovery
        self.key = 'engineering:' + run
        self.lock = RLock()
        self.state = recovery.progress(self.key)
        if self.state is None:
            self.state = dict(schema=1, binding=json.loads(canonical(binding)), records={},
                              decisions={}, questions={}, next_action='continue', stop_reason=None)
        if type(self.state.get('schema')) is not int or self.state['schema'] != 1:
            raise ValueError('unsupported_checkpoint_version')
        if canonical(self.state['binding']) != canonical(binding):
            self.block('binding_changed')

    def _save(self):
        self.recovery.progress(self.key, self.state)

    def transition(self, **update):
        with self.lock:
            self.state.update(update)
            self._save()

    def block(self, reason):
        with self.lock:
            self.state.update(next_action='stop', stop_reason=reason)
            self._save()
        raise ValueError(reason)

    def perform(self, operation, parameters, action, *, readback=None):
        with self.lock:
            if self.state['stop_reason']:
                raise ValueError(self.state['stop_reason'])
            record = self.state['records'].get(operation)
            if record is not None:
                if canonical(record['parameters']) != canonical(parameters):
                    self.block('phase_binding_changed')
                if record['status'] != 'completed':
                    self.block('phase_unconfirmed')
                return json.loads(canonical(record['result']))
            if not self.recovery.reserve_effect(self.key + ':' + operation,
                    fingerprint([self.state['binding'], parameters])):
                self.block('phase_unconfirmed')
            self.state['records'][operation] = dict(parameters=parameters, status='started')
            self._save()
        try:
            result = action()
            candidate = readback() if readback else None
        except Exception as error:
            with self.lock:
                if isinstance(error, CodexRequestDeadline):
                    self.state['records'][operation]['failure_reason'] = 'codex_request_deadline'
                self.state.update(next_action='stop', stop_reason='phase_unconfirmed')
                self._save()
            raise
        with self.lock:
            self.state['records'][operation] = dict(parameters=parameters, status='completed', result=result)
            if candidate is not None:
                self.state['candidate'] = candidate
            self._save()
        return result

    def require_decision(self, name, question):
        return self.require_decisions({name: question})[name]

    def require_decisions(self, questions):
        with self.lock:
            if self.state['stop_reason'] not in (None, 'human_required'):
                raise ValueError(self.state['stop_reason'])
            answers = {}
            for name, question in questions.items():
                scope = fingerprint([self.state['binding'], name, question])
                previous = self.state['decisions'].get(scope)
                if previous is not None:
                    answers[name] = previous['value']
                else:
                    self.state['questions'][name] = dict(question=question, scope=scope)
            if self.state['questions']:
                self.transition(next_action='wait_human', stop_reason='human_required')
                raise ValueError('human_required')
            return answers

    def record_decision(self, name, value, *, scope):
        """Trusted owner input only; never expose this method as a model tool."""
        with self.lock:
            question = self.state['questions'].get(name)
            if (self.state['stop_reason'] != 'human_required' or question is None
                    or question['scope'] != scope or not isinstance(value, str) or not value.strip()):
                raise ValueError('decision_scope_changed')
            self.state['decisions'][scope] = dict(name=name, question=question['question'], value=value)
            del self.state['questions'][name]
            if not self.state['questions']:
                self.state.update(next_action='continue', stop_reason=None)
            self._save()


def prepare_planning(checkpoint, role, phase, context, tools, requirements):
    """Prepare a planning artifact; owner answers enter only via record_decision."""
    skills = dict(clarify='grill-with-docs', spec='to-spec', tickets='to-tickets')
    skill = skills[phase]
    role.validate_phase(phase, tools)
    checkpoint.require_decisions(requirements)
    decisions = {scope: saved for scope, saved in checkpoint.state['decisions'].items()
                 if saved['name'] not in requirements or requirements[saved['name']] == saved['question']}
    parameters = dict(context=context, requirements=requirements, decisions=decisions, profile=role.profile_digest,
                      bundle=bundle_digest(role.bundle))
    artifact = checkpoint.perform('planning:' + phase + ':' + fingerprint(decisions), parameters,
        lambda: role.execute(phase, skill, context | dict(decisions=decisions), tools))
    try:
        parsed = json.loads(artifact['result'])
    except (ValueError, TypeError, KeyError):
        checkpoint.block('planning_result_invalid')
    if (not isinstance(parsed, dict) or not isinstance(parsed.get('body'), str)
            or not parsed['body'].strip() or not isinstance(parsed.get('questions'), list)
            or any(not isinstance(q, dict) or set(q) != {'name', 'question'}
                   or any(not isinstance(v, str) or not v.strip() for v in q.values())
                   for q in parsed['questions'])):
        checkpoint.block('planning_result_invalid')
    questions = {q['name']: q['question'] for q in parsed['questions']}
    if len(questions) != len(parsed['questions']):
        checkpoint.block('planning_result_invalid')
    checkpoint.require_decisions(questions)
    result = dict(next_action='planning_prepared', artifact=artifact)
    checkpoint.transition(outcome=result, next_action='planning_prepared', stop_reason=None)
    return result


def resume_engineering(recovery, run, role, goal, tools, snapshot, check, *, profile_revision, requirements=None,
                       max_repairs=3, owner_patch=None):
    """Resume the offline engineering controller under the caller's claim lock."""
    from tools.deerflow_engineering import engineering_pass

    binding = dict(goal=goal, profile=profile_revision, skill_profile=role.profile_digest,
                   bundle=bundle_digest(role.bundle))
    if max_repairs != 3:
        binding['max_repairs'] = max_repairs
    if owner_patch is not None:
        binding['owner_patch'] = fingerprint(owner_patch)
    checkpoint = EngineeringCheckpoint(recovery, run, binding)
    from tools.deerflow_skills import SkillAdmissionError
    try:
        role.validate(tools)
    except SkillAdmissionError:
        checkpoint.transition(next_action='stop', stop_reason='skill_admission_revoked')
        raise
    if any(record['status'] != 'completed' for record in checkpoint.state['records'].values()):
        checkpoint.block('phase_unconfirmed')
    def verify_saved_candidate():
        if 'candidate' in checkpoint.state and snapshot() != checkpoint.state['candidate']:
            checkpoint.block('candidate_changed')

    if checkpoint.state['stop_reason'] == 'implementation_blocked':
        verify_saved_candidate()
        return checkpoint.state['outcome']
    try:
        answers = checkpoint.require_decisions(requirements or {})
    except ValueError:
        if checkpoint.state['stop_reason'] == 'human_required':
            return dict(next_action='wait_human', stop_reason='human_required',
                        questions=checkpoint.state['questions'])
        raise
    verify_saved_candidate()
    counters = {}

    def record(kind, parameters, action):
        with checkpoint.lock:
            index = counters.get(kind, 0)
            counters[kind] = index + 1
        return checkpoint.perform(kind + ':' + str(index), parameters, action, readback=snapshot)

    class DurableRole:
        def execute(self, phase, skill, context, capabilities):
            return record('role:' + phase, dict(skill=skill, context=context),
                          lambda: role.execute(phase, skill, context, capabilities))

    def blocked_unchanged(attempt, before_tree):
        # Replay already executed repairs. For the last implementation use
        # its own observed tree, including in journals predating this guard.
        records = checkpoint.state['records']
        if f'role:implement:{attempt + 1}' in records:
            return False
        return checkpoint.state['candidate']['tree'] == before_tree

    context = goal | (dict(owner_decisions=answers) if answers else {})
    result = engineering_pass(DurableRole(), context, tools,
        lambda: record('snapshot', {}, snapshot), lambda: record('check', {}, check),
        max_repairs=max_repairs, blocked_unchanged=blocked_unchanged, owner_patch=owner_patch)
    if result.get('head') is not None and any(result.get(k) != value for k, value in snapshot().items()):
        checkpoint.block('candidate_changed')
    checkpoint.transition(outcome=result, next_action=result['next_action'], stop_reason=result.get('stop_reason'))
    return result
