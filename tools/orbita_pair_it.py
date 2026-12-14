"""Operator-facing exact-candidate waiting; never grants authority to the model."""
import json
import subprocess

from tools.cycle_recovery import canonical, fingerprint
from tools.orbita_operator_it_policy import admit, candidate_binding, check_candidate
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_pilot_worker import PilotStop, RunnerDeadline


def read_it_evidence(recovery, run):
    """Expose recorded stage reports even when a later stage stopped or disappeared."""
    saved = recovery.progress('queue-it-wait:' + run)
    if saved is None:
        return {}
    request = saved['it']
    if saved['status'] == 'waiting_it':
        # Older journals copied unverified operator input before admission.
        request = request | dict(review=None)
    stages = []
    for index, name in enumerate(('targeted', 'full')):
        key = 'queue-it-stage:' + request['binding'] + ':' + str(index)
        receipt = recovery.progress(key)
        if receipt is not None:
            stages.append(dict(stage=name, **receipt))
        elif recovery.effect_reserved(key, request['binding']):
            stages.append(dict(stage=name, status='unknown'))
    return dict(candidate=saved['candidate'], it=request | dict(stages=stages))


def check_or_wait(cycle, ports, guard, result, *, launch_expires):
    project, recovery = cycle.project, cycle.recovery
    run = project.queue_window.run
    bound = recovery.progress('profile:' + run)['claim_profile']
    context = candidate_binding(project.packet, bound, project.baseline, project.files(), project.file_modes)
    digest = fingerprint(context)
    window = project.queue_window
    deadline = window.runner_deadline()
    deadline = RunnerDeadline(deadline.clock_id, min(deadline.expires, launch_expires))
    key = 'queue-it-wait:' + run
    execution_key = 'queue-it-execution:' + digest
    request = dict(context=context, binding=digest, review=None)
    guard()
    # Re-entry must not overwrite an admitted execution with unverified operator input.
    executed = recovery.progress(execution_key)
    if executed is None:
        waiting = recovery.progress(key, result | dict(status='waiting_it', it=request))
    if ports.grant() is None:
        if executed is not None:
            raise ScopeStop('queue_it_permission_missing')
        return waiting

    def read_review():
        guard()
        return json.loads(canonical(ports.review()))

    def read_grant():
        guard()
        grant = json.loads(canonical(ports.grant()))
        if (not isinstance(grant, dict) or 'review_digest' not in grant
                or grant['review_digest'] != fingerprint(read_review())):
            raise ScopeStop('queue_it_review_changed')
        if type(grant.get('expires_at')) not in (int, float) or grant['expires_at'] > deadline.expires:
            raise ScopeStop('queue_it_grant_outside_window')
        return {k: v for k, v in grant.items() if k != 'review_digest'}

    admission = admit(context, read_grant, read_review)
    authorization = fingerprint([admission.grant_json, admission.review_json])
    execution = dict(binding=digest, authorization=authorization)
    if recovery.initial_progress(execution_key, execution) != execution:
        raise ScopeStop('queue_it_receipt_changed')
    request['review'] = json.loads(admission.review_json)
    request['grant'] = json.loads(admission.grant_json)
    recovery.progress(key, result | dict(status='running_it', it=request))

    def runner(*args, **kwargs):
        guard()
        try:
            return ports.runner(*args, **kwargs)
        except (ScopeStop, PilotStop):
            raise
        except (OSError, RuntimeError, subprocess.SubprocessError):
            raise ScopeStop('queue_it_outcome_unknown') from None

    checks = check_candidate(context, project.files(), project.file_modes, recovery,
        deadline=admission.deadline(deadline), runner=runner, admission=admission,
        baseline_reproduction=context['tree'] == context['base_tree'])
    guard()
    return recovery.progress(key, result | dict(status='it_passed' if checks['status'] == 'passed' else 'it_failed',
        it=request | dict(checks=checks), closed_stages=['publication', 'closeout', 'handoff']))
