"""Trusted first-task composition; each stage retains its own admission boundary."""
import json
from pathlib import Path

from tools.cycle_recovery import fingerprint
from tools.engineering_resume import EngineeringCheckpoint
from tools.deerflow_engineering import criteria_plan
from tools.orbita_operator_queue import ScopeStop


def prepare_candidate(recovery, run, role, goal, tools, snapshot, bound, corrections=()):
    checkpoint = EngineeringCheckpoint(recovery, run + ':before-it',
        dict(goal=goal, claim=bound, profile=role.profile_digest))
    if len(corrections) > 2:
        checkpoint.block('repair_budget_exhausted')
    previous = checkpoint.state.get('corrections', [])
    if list(corrections[:len(previous)]) != previous:
        checkpoint.block('correction_binding_changed')
    if any(not isinstance(c, dict) or set(c) != {'tree', 'feedback'}
           or not isinstance(c['tree'], str) or not isinstance(c['feedback'], str)
           or not c['feedback'].strip() for c in corrections):
        checkpoint.block('correction_binding_changed')
    if checkpoint.state.get('candidate') is not None and snapshot() != checkpoint.state['candidate']:
        checkpoint.block('candidate_changed')
    baseline = checkpoint.perform('baseline', {}, snapshot)
    context = goal | baseline | dict(phase='plan')
    plan = checkpoint.perform('plan', context,
        lambda: role.execute('plan', 'tdd', context, tools))
    try:
        criteria_plan(json.loads(plan['result']), goal['criteria'])
    except (ValueError, TypeError, KeyError):
        checkpoint.block('criteria_plan_incomplete')
    context = goal | baseline | dict(phase='implement', artifacts=[plan], checks=[])
    checkpoint.perform('implement', context,
        lambda: role.execute('implement', 'implement', context, tools), readback=snapshot)
    for index, correction in enumerate(corrections):
        operation = 'correction:' + str(index)
        before = checkpoint.perform(operation + ':base', {}, snapshot)
        if correction['tree'] != before['tree']:
            checkpoint.block('correction_binding_changed')
        context = goal | before | dict(phase='implement', artifacts=[plan], checks=[], correction=correction)
        checkpoint.perform(operation, context,
            lambda: role.execute('implement', 'implement', context, tools), readback=snapshot)
        checkpoint.transition(corrections=list(corrections[:index + 1]))
    result = snapshot() | dict(claim=bound['claim'], binding=fingerprint(bound))
    checkpoint.transition(next_action='candidate_prepared')
    return result


def run_candidate(packet, recovery, ports, guard, *, task=None):
    from tools.orbita_operator_adapters import assemble_queue_candidate
    from tools.orbita_pair_provider import PairEngineeringRole

    from tools.orbita_operator_adapters import task_base
    task = task or packet['tasks'][0]
    revision, _ = task_base(packet, task, recovery)
    inputs = ports.candidate
    from tools.orbita_pair_evidence import require_known_review
    require_known_review(recovery, task['run'])
    from tools.orbita_pair_it import read_it_evidence
    prior = read_it_evidence(recovery, task['run'])
    if any(stage.get('status') == 'unknown' for stage in prior.get('it', {}).get('stages', [])):
        raise ScopeStop('queue_it_outcome_unknown')
    if (inputs['goal'].get('revision') != revision
            or inputs['goal'].get('issue_number') != task['issue']):
        raise ScopeStop('queue_adapter_inputs_changed')
    role = PairEngineeringRole(inputs['bundle'], guard)
    def forbidden_runner(*args, **kwargs):
        raise ScopeStop('queue_it_stage_closed')
    cycle = assemble_queue_candidate(packet, state=Path(recovery.path).parent,
        recovery=recovery, baseline=inputs['baseline'], modes=inputs['modes'], goal=inputs['goal'],
        issue_body=inputs['issue_body'], parent_date=inputs['parent_date'], role=role,
        github=ports.github, post=ports.post, runner=forbidden_runner, before_it=True,
        corrections=inputs.get('corrections', ()),
        permission=lambda phase, *_: guard() if phase in ('claim', 'engineering') else False)
    result = cycle.run(task['run'], task=cycle.project.queue_window.expected_task() if task['issue'] == 21 else None)
    if result.get('stop_reason') == 'claim_unconfirmed':
        return dict(status='claim_unconfirmed', reason='claim_unconfirmed', authorized=False,
                    packet=fingerprint(packet), closed_stages=['model', 'it', 'publication', 'closeout', 'handoff'])
    if result.get('next_action') != 'candidate_prepared':
        raise ScopeStop(result.get('stop_reason') or 'queue_candidate_unconfirmed')
    candidate = result['candidate'] | dict(changed_paths=sorted(
        p for p, data in cycle.project.files().items() if data != cycle.project.baseline[p]))
    guard()
    result = dict(status='candidate_prepared', authorized=False, packet=fingerprint(packet), candidate=candidate,
                  closed_stages=['it', 'publication', 'closeout', 'handoff'])
    if getattr(ports, 'it', None) is not None:
        from tools.orbita_pair_it import check_or_wait
        result = check_or_wait(cycle, ports.it, guard, result, launch_expires=ports.permission()['expires_at'])
    if result['status'] == 'it_passed' and getattr(ports, 'evidence', None) is not None:
        from tools.orbita_pair_evidence import assess_result
        result = assess_result(cycle, ports.evidence, guard, result)
    if (task['issue'] == 20 and result['status'] == 'evidence_ready' and not candidate['changed_paths']
            and getattr(ports, 'completion', None) is not None):
        from tools.orbita_pair_closeout import complete_unchanged
        result = complete_unchanged(packet, recovery, ports, guard, result)
    elif (task['issue'] == 20 and result['status'] == 'evidence_ready' and candidate['changed_paths']
            and getattr(ports, 'publication', None) is not None):
        from tools.orbita_pair_publication import complete_changed
        result = complete_changed(packet, recovery, ports, guard, result)
    return result
