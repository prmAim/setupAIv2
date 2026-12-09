"""Exact-tree IT admission owned by the broker, never supplied by candidate code.

The disposable engine is privileged: internal networking is not a kernel
security boundary. Both an independent safety review and an operator's bounded
IT-only grant are required before proposed code may reach that engine.
"""
from dataclasses import dataclass
import json
import math
import re

from tools.cycle_recovery import canonical, fingerprint, validate_files
from tools.orbita_operator_packet import validate, task_for
from tools.orbita_operator_queue import ScopeStop
from tools.project_gate import tree_id


def clock_now():
    from tools.orbita_pilot_worker import _clock_id, _now
    return _clock_id(), _now()


def candidate_binding(packet, bound, baseline, candidate, modes):
    validate(packet)
    validate_files(baseline)
    validate_files(candidate)
    claim = bound['claim']
    task = task_for(packet, claim['number'])
    if (task is None or claim['repo'] != packet['repository'] or claim['owner'] != packet['owner']
            or claim['run_id'] != task['run'] or bound['profile'] != task['profile']
            or bound['packet'] != packet['scopes_digest']
            or bound['predecessor'] != task['predecessor']
            or tree_id(baseline, modes) != bound['tree']
            or set(modes) != set(baseline) or set(candidate) != set(baseline)
            or any(mode not in ('100644', '100755') for mode in modes.values())
            or any(modes.get(path) != '100644' for path in task['profile']['writable_files'])):
        raise ScopeStop('queue_it_claim_or_base_changed')
    if (claim['number'] == 20 and (bound['revision'] != packet['initial_revision']
                                  or bound['tree'] != packet['initial_tree'])
            or claim['number'] == 21 and not re.fullmatch('[a-f0-9]{64}', str(bound['predecessor_digest']))):
        raise ScopeStop('queue_it_claim_or_base_changed')
    changed = sorted(path for path in baseline if baseline[path] != candidate[path])
    if not set(changed) <= set(task['profile']['writable_files']):
        raise ScopeStop('write_outside_issue_scope')
    for path in changed:
        if not 0 < len(candidate[path]) <= 1024 * 1024:
            raise ScopeStop('invalid_replacement')
        candidate[path].decode('utf-8')
    return json.loads(canonical(dict(schema=1, packet=fingerprint(packet), claim_profile=fingerprint(bound),
        claim=claim, base_revision=bound['revision'], base_tree=bound['tree'],
        tree=tree_id(candidate, modes), changed=changed, checks=task['profile']['checks'],
        runner_image=packet['runner_image'], engine_image=packet['engine_image'],
        engine_images=packet['engine_images'], skills_bundle=packet['skills_bundle'],
        policy=packet['it_policy'])))


@dataclass(frozen=True)
class ITAdmission:
    """Process-local capability, reconstructed only from the broker's private ledger."""
    context_json: str
    grant_json: str
    review_json: str
    read_grant: object
    read_review: object
    clock: object

    def check(self, tree, commands, image):
        context = json.loads(self.context_json)
        grant = json.loads(self.grant_json)
        clock_id, now = self.clock()
        if (canonical(self.read_grant()) != self.grant_json
                or canonical(self.read_review()) != self.review_json
                or clock_id != grant['clock_id'] or not grant['issued_at'] <= now < grant['expires_at']):
            raise ScopeStop('queue_it_admission_revoked')
        allowed = [((c['cwd'], tuple(c['argv'])),) for c in context['checks']]
        if tree != context['tree'] or image != context['runner_image'] or commands not in allowed:
            raise ScopeStop('queue_it_target_changed')

    def deadline(self, deadline):
        from tools.orbita_pilot_worker import RunnerDeadline
        grant = json.loads(self.grant_json)
        deadline.timeout(3600)
        if deadline.clock_id != grant['clock_id']:
            raise ScopeStop('queue_it_clock_changed')
        return RunnerDeadline(deadline.clock_id, min(deadline.expires, grant['expires_at']))


def admit(context, read_grant, read_review, *, clock=None):
    """Callbacks read trusted controller records; no network or execution occurs."""
    digest = fingerprint(context)
    grant, review = read_grant(), read_review()
    if not isinstance(grant, dict) or grant.get('authorized') is not True:
        raise ScopeStop('queue_it_permission_missing')
    clock = clock or clock_now
    clock_id, now = clock()
    if (set(grant) != {'binding', 'authorized', 'owner', 'clock_id', 'issued_at', 'expires_at'}
            or grant['binding'] != digest or grant['owner'] != context['claim']['owner']
            or grant['clock_id'] != clock_id
            or any(type(grant[k]) not in (int, float) or not math.isfinite(grant[k])
                   for k in ('issued_at', 'expires_at'))
            or not 0 < grant['expires_at'] - grant['issued_at'] <= context['policy']['grant_seconds']
            or not 0 <= grant['issued_at'] <= now < grant['expires_at']):
        raise ScopeStop('queue_it_grant_invalid')
    if (not isinstance(review, dict) or set(review) != {'binding', 'approved', 'independent',
            'reviewer_run', 'role', 'skills_bundle', 'findings', 'tests_preserved'}
            or review['binding'] != digest or review['approved'] is not True
            or review['independent'] is not True or review['tests_preserved'] is not True
            or review['findings'] != [] or review['role'] != 'it-safety'
            or review['skills_bundle'] != context['skills_bundle']
            or not re.fullmatch('[a-f0-9]{32}', str(review['reviewer_run']))
            or review['reviewer_run'] == context['claim']['run_id']):
        raise ScopeStop('queue_it_review_unconfirmed')
    return ITAdmission(canonical(context), canonical(grant), canonical(review), read_grant, read_review, clock)


def admitted_deadline(admission, tree, commands, image, deadline):
    """Revalidate broker authority at each engine/runner entry boundary."""
    if not isinstance(admission, ITAdmission):
        raise ValueError('invalid IT admission')
    admission.check(tree, commands, image)
    return admission.deadline(deadline)


def check_candidate(context, files, modes, recovery, *, deadline, runner=None, baseline_reproduction=False,
                    admission=None):
    """Run each fixed stage once, preserving an unknown result as a stop."""
    from tools.orbita_runner import verify_stage
    from tools.verify_orbita_postgres import run_reviewed, check_it_coverage
    if baseline_reproduction and (context['tree'] != context['base_tree'] or context['changed']):
        raise ScopeStop('queue_it_reproduction_not_baseline')
    digest = fingerprint(context)
    admission = admission or admit(context, lambda: recovery.progress('queue-it-grant:' + digest),
                                  lambda: recovery.progress('queue-it-review:' + digest))
    if admission.context_json != canonical(context):
        raise ScopeStop('queue_it_target_changed')
    authorization = fingerprint([admission.grant_json, admission.review_json])
    reports = []
    for index, check in enumerate(context['checks']):
        commands = ((check['cwd'], tuple(check['argv'])),)
        admission.check(tree_id(files, modes), commands, context['runner_image'])
        key = 'queue-it-stage:' + digest + ':' + str(index)
        saved = recovery.progress(key)
        if saved is None:
            if recovery.effect_reserved(key, digest):
                raise ScopeStop('queue_it_outcome_unknown')
            if deadline is None and runner is None:
                from tools.orbita_pilot_worker import RunnerDeadline
                deadline = RunnerDeadline.after(3600)
            if not recovery.reserve_effect(key, digest):
                raise ScopeStop('queue_it_outcome_unknown')
            report = (runner or run_reviewed)(files, modes, commands, deadline=deadline, admission=admission)
            admission.check(tree_id(files, modes), commands, context['runner_image'])
            saved = dict(binding=digest, authorization=authorization, report=report)
            recovery.progress(key, saved)
        if saved['binding'] != digest or saved.get('authorization') != authorization:
            raise ScopeStop('queue_it_receipt_changed')
        report = saved['report']
        if (report['status'] not in ('passed', 'failed') or report['tree'] != context['tree']
                or report['image'] != context['runner_image'] or report['tracked_inputs_unchanged'] is not True
                or not re.fullmatch('orbita-it-[a-f0-9]{32}', str(report['network']))
                or not re.fullmatch('[a-f0-9]{64}', str(report['container']))
                or len(report['stages']) != 1):
            raise ScopeStop('queue_it_checks_unconfirmed')
        if report['status'] == 'failed':
            stage = report['stages'][0]
            records = stage.get('test_reports')
            if (not baseline_reproduction or index != 0 or type(stage.get('exit')) is not int
                    or stage['exit'] == 0 or not isinstance(records, list) or not records
                    or any(not isinstance(r, dict) or type(r.get('failures')) is not int or type(r.get('tests')) is not int
                           or not 0 <= r['failures'] <= r['tests'] for r in records)
                    or not any(r['failures'] for r in records)):
                raise ScopeStop('queue_it_checks_unconfirmed')
            # Validate every other field, including errors, skipped tests and
            # the exact required classes. Only assertion failures establish RED.
            verify_stage(stage | dict(exit=0, test_reports=[r | dict(failures=0) for r in records]), *commands[0])
            return dict(status='failed', binding=digest, reports=[report], live_authorized=False)
        verify_stage(report['stages'][0], *commands[0])
        if index == 1 and check_it_coverage(report, files)['status'] != 'passed':
            raise ScopeStop('queue_it_coverage_unconfirmed')
        admission.check(tree_id(files, modes), commands, context['runner_image'])
        reports.append(report)
    return dict(status='passed', binding=digest, reports=reports, live_authorized=False)
