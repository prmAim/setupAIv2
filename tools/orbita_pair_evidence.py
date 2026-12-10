"""Candidate evidence before publication; observations are owned by the operator."""
import json

from tools.cycle_recovery import canonical, fingerprint
from tools.orbita_pair_observations import measured, measurement_source
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_queue_evidence import evaluate, matrix
from tools.select_issue import unique_object


def reject_constant(value):
    raise ValueError('nonfinite JSON number')


def read_result_evidence(recovery, run):
    saved = recovery.progress('queue-candidate-evidence:' + run)
    return {} if saved is None else {k: saved[k] for k in ('evidence', 'review', 'limitations')}


def require_known_review(recovery, run):
    saved = recovery.progress('queue-candidate-evidence:' + run)
    if saved is not None and saved['status'] == 'reviewing':
        receipt = saved['evidence']
        review = recovery.progress('queue-candidate-review:' + run + ':' + receipt['binding']['tree'])
        if not valid_review(receipt, review):
            raise ScopeStop('queue_result_review_unconfirmed')


def valid_review(receipt, saved):
    if not isinstance(saved, dict):
        return False
    verdict = saved.get('verdict')
    return (saved.get('binding') == fingerprint(receipt) and isinstance(verdict, dict)
            and set(verdict) == {'approved', 'binding', 'tree', 'findings'}
            and verdict['binding'] == fingerprint(receipt) and verdict['tree'] == receipt['binding']['tree']
            and verdict['approved'] is True and verdict['findings'] == [])


def assess_result(cycle, ports, guard, result):
    project, recovery = cycle.project, cycle.recovery
    number = project.queue_window.number
    rows = matrix(number)
    binding = dict(repository=project.packet['repository'], issue=number,
        run=project.queue_window.run, head=result['candidate']['head'],
        tree=result['candidate']['tree'], criteria=fingerprint(rows))
    if (binding['head'] == cycle.revision
            and binding['tree'] == project.draft.profile.project_tree):
        binding['main_sha'] = binding['head']
    document = json.loads(canonical(ports.read()))
    observations, history = read_measurements(document, result, binding, rows)
    receipt = dict(binding=binding, matrix=rows, observations=observations, history=history,
        reports=document, evidence=evaluate(rows, binding, observations, history=history, files=project.files(),
                                           required_history_paths=project.files()))
    guard()
    review = None
    complete = all(row['met'] for row in receipt['evidence'].values())
    saved_result = result | dict(status='reviewing' if complete else 'partial', evidence=receipt, review=None,
        reason=None if complete else 'queue_evidence_incomplete',
        limitations=['Real tariff and external HALTED/SELL qualification are not established by simulator evidence.'])
    key = 'queue-candidate-evidence:' + binding['run']
    recovery.progress(key, saved_result)
    if complete:
        review = review_result(cycle, guard, receipt)
    return recovery.progress(key, saved_result | dict(status='evidence_ready' if complete else 'partial', review=review))


def read_measurements(document, result, binding, rows):
    if document is None:
        return {}, {}
    if (not isinstance(document, dict) or set(document) != {'schema', 'context', 'stage_report', 'producer', 'reports', 'history'}
            or type(document['schema']) is not int or document['schema'] != 1
            or document['context'] != result['it']['context']
            or document['stage_report'] != fingerprint(result['it']['checks']['reports'][-1])
            or document['producer'] != 'orbita-simulator-postgres-v1'
            or not isinstance(document['reports'], list) or not isinstance(document['history'], dict)):
        raise ScopeStop('queue_measurement_binding_changed')
    names = {name for row in rows for name in row['observations']}
    observations = {}
    for report in document['reports']:
        if (not isinstance(report, dict) or set(report) != {'observation', 'source', 'data', 'urls'}
                or not isinstance(report['observation'], str) or report['observation'] not in names
                or report['observation'] in observations):
            raise ScopeStop('queue_measurement_report_invalid')
        name = report['observation']
        source = measurement_source(name)
        passed = report['source'] == source and measured(name, report['data'])
        observations[name] = dict(binding=binding, status='passed' if passed else 'failed', scope='synthetic',
                                  urls=report['urls'])
    return observations, document['history']


def review_result(cycle, guard, receipt):
    from tools.orbita_pair_provider import PairEngineeringRole
    project, recovery = cycle.project, cycle.recovery
    binding = receipt['binding']
    digest = fingerprint(receipt)
    key = 'queue-candidate-review:' + binding['run'] + ':' + binding['tree']
    context = dict(phase='review-result', criteria=list(receipt['evidence']), head=binding['head'],
        tree=binding['tree'], evidence_digest=digest, receipt=receipt,
        files={p: data.decode('utf-8', errors='replace') for p, data in project.files().items()})
    saved = recovery.progress(key)
    if saved is None:
        if not recovery.reserve_effect(key, digest):
            raise ScopeStop('queue_result_review_unconfirmed')
        guard()
        role = PairEngineeringRole(project.role.bundle, guard)
        try:
            response = role.execute('review-result', 'code-review', json.loads(canonical(context)), ())
            verdict = json.loads(response['result'], object_pairs_hook=unique_object, parse_constant=reject_constant)
        except (ValueError, TypeError, KeyError, OSError):
            raise ScopeStop('queue_result_review_unconfirmed') from None
        guard()
        saved = recovery.initial_progress(key, dict(binding=digest, response=response, verdict=verdict))
    if not valid_review(receipt, saved):
        raise ScopeStop('queue_result_review_unconfirmed')
    guard()
    return dict(binding=digest, tree=binding['tree'], approved=True, independent=True,
                reviewer=fingerprint(context) + '-review-result', findings=[],
                skill_digest=saved['response']['skill_digest'])
