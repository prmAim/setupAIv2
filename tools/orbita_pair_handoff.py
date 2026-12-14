"""Durable delivery of the controller-selected second task of a sealed pair."""
from tools.cycle_next import NextWork
from tools.cycle_recovery import canonical, fingerprint
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_queue_window import QueueWindow
from tools.select_issue import select
from tools.cycle_recovery import Recovery, completion_ready
from tools.orbita_pair_admission import check_permission, operator_identity
from tools import orbita_pilot_worker as clock


class PairReceiver:
    def __init__(self, recovery, packet):
        self.recovery = recovery
        self.operation = packet['tasks'][0]['run'] + ':dispatch'
        self.task = dict(repository=packet['repository'], issue_number=21,
                         run_id=packet['tasks'][1]['run'], ready=True)

    def observe(self, operation):
        if operation != self.operation:
            raise ScopeStop('queue_task_limit')
        return self.recovery.progress('queue-receiver:' + operation)

    def deliver(self, operation, task):
        if operation != self.operation or task != self.task:
            raise ScopeStop('queue_task_limit')
        binding = fingerprint(task)
        if self.recovery.initial_progress('queue-receiver:' + operation, binding) != binding:
            raise ScopeStop('queue_dispatch_binding_changed')


def handoff(packet, recovery, ports, guard, result):
    run = packet['tasks'][0]['run']
    recovery.initial_progress('queue-handoff-result:' + run, result)
    window = QueueWindow(recovery, packet, run, repository=packet['repository'])
    profile = dict(version=2, repo=packet['repository'], base='main', order='number_ascending',
                   trusted_user_ids=[packet['owner']], required_skills=[], required_mcp=[])
    def choose():
        return window.selection(select(['orbita'], {'orbita': profile}, ports.github))
    progress = NextWork(choose, PairReceiver(recovery, packet), guard).finish(
        recovery, run, result['completion'])
    completed = result | dict(completion=progress)
    return completed | dict(pair=dict(results=[completed], dispatches=int(progress['next_action'] == 'dispatched')))


def second_inputs(packet, recovery, ports):
    """Build only from the confirmed predecessor package and fresh second Issue."""
    import base64
    import json
    from tools.orbita_operator_adapters import task_base
    from tools.orbita_queue_evidence import matrix
    from tools.project_gate import tree_id
    task = packet['tasks'][1]
    revision, tree = task_base(packet, task, recovery)
    package = recovery.read(packet['tasks'][0]['run'] + ':candidate:' + tree)
    files = {p: base64.b64decode(b, validate=True) for p, b in package['files'].items()}
    if tree_id(files, package['modes']) != tree:
        raise ScopeStop('queue_confirmed_tree_changed')
    permission = json.loads(canonical(ports.permission()))
    check_permission(packet, permission)
    binding = dict(packet=fingerprint(packet), permission=fingerprint(permission))
    if (recovery.progress('queue-admission:' + packet['tasks'][0]['run'] + ':binding') != binding
            or ports.identity() != operator_identity(packet)):
        raise ScopeStop('queue_admission_binding_changed')
    prefix = 'repos/' + packet['repository']
    issue = ports.github(['--method', 'GET', prefix + '/issues/21'])
    commit = ports.github(['--method', 'GET', prefix + '/git/commits/' + revision])
    if commit['sha'] != revision or commit['tree']['sha'] != tree:
        raise ScopeStop('queue_source_base_changed')
    goal = dict(repository=packet['repository'], issue_number=21, revision=revision,
                goal=(issue.get('title') or 'Orbita #21') + '\n' + issue['body'], criteria=[r['criterion'] for r in matrix(21)],
                constraints=['Sealed Orbita pair; no third task or night execution.'], decisions=[])
    inputs = dict(baseline=files, modes=package['modes'], goal=goal, issue_body=issue['body'],
                  bundle=ports.candidate['bundle'], parent_date=commit['committer']['date'], corrections=[])
    return inputs


def continue_pair(packet, state, *, ports=None):
    from copy import copy
    from tools.orbita_pair_admission import launch_task
    recovery = Recovery(state)
    key = 'queue-pair-entry:' + packet['tasks'][0]['run']
    saved = recovery.progress(key)
    if saved and saved['packet'] != fingerprint(packet):
        return dict(status='stopped', reason='queue_admission_binding_changed', authorized=False)
    if saved and saved['status'] == 'stopped':
        return saved
    stopped = recovery.progress('queue-window:' + packet['tasks'][0]['run'] + ':stop')
    if stopped is None and saved and saved['status'] == 'completed':
        receiver = PairReceiver(recovery, packet)
        if (len(saved['pair']['results']) == 2
                and receiver.observe(receiver.operation) == fingerprint(receiver.task)
                and all(completion_ready(r.get('completion')) and r['completion'] == recovery.progress(t['run'])
                        for t, r in zip(packet['tasks'], saved['pair']['results'], strict=True))):
            return saved
        return recovery.progress(key, saved | dict(status='stopped', reason='queue_completion_unconfirmed'))
    results = []
    try:
        if stopped is not None:
            raise ScopeStop(stopped['reason'])
        first = recovery.progress('queue-admission:' + packet['tasks'][0]['run'])
        previous = recovery.progress(packet['tasks'][0]['run']) or {}
        confirmed = recovery.progress('queue-handoff-result:' + packet['tasks'][0]['run'])
        if previous.get('next_action') != 'dispatched':
            first = launch_task(packet, state, ports=ports, advance=True)
        elif first is None or first.get('status') != 'completed' or first == confirmed:
            # A crash can occur after delivery but before the admission result is saved.
            if confirmed is None or not completion_ready(confirmed.get('completion')):
                raise ScopeStop('queue_predecessor_unconfirmed')
            first = confirmed | dict(completion=previous)
        if first is None:
            raise ScopeStop('queue_predecessor_unconfirmed')
        results.append({k: v for k, v in first.items() if k != 'pair'})
        previous = recovery.progress(packet['tasks'][0]['run']) or {}
        if previous.get('next_action') == 'dispatched':
            receiver = PairReceiver(recovery, packet)
            if (not completion_ready(previous) or first.get('completion') != previous
                    or first.get('packet') != fingerprint(packet)
                    or receiver.observe(receiver.operation) != fingerprint(receiver.task)):
                raise ScopeStop('queue_predecessor_unconfirmed')
            second = recovery.progress('queue-admission:' + packet['tasks'][1]['run'])
            if second is not None and second['status'] == 'completed':
                # Both task receipts may be durable while the aggregate still
                # reflects an earlier waiting state. Readback grants no effects.
                result = launch_task(packet, state, ports=ports)
            elif ports is None:
                from tools.orbita_pair_runtime import default_pair_ports
                ports = default_pair_ports(packet)
                inputs = second_inputs(packet, recovery, ports)
                ports = default_pair_ports(packet, task=packet['tasks'][1],
                    base=(inputs['goal']['revision'], previous['binding']['expected']['tree']), candidate=inputs)
                result = launch_task(packet, state, ports=ports)
            else:
                inputs = second_inputs(packet, recovery, ports)
                ports = copy(ports)
                ports.candidate = inputs
                result = launch_task(packet, state, ports=ports)
            results.append(result)
        else:
            result = first
            if result['status'] == 'completed':
                result = result | dict(status='stopped', reason=previous.get('stop_reason') or 'queue_handoff_unconfirmed')
    except (ScopeStop, clock.PilotStop) as error:
        result = dict(status='stopped', reason=str(error), authorized=False)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        result = dict(status='stopped', reason='queue_second_factory_unconfirmed', authorized=False)
    for task in packet['tasks'][len(results):]:
        prior = recovery.progress('queue-admission:' + task['run'])
        if stopped and task['run'] == stopped['run'] and (prior or {}).get('status') != 'completed':
            from tools.orbita_pair_it import read_it_evidence
            prior = (prior or {}) | result | read_it_evidence(recovery, task['run'])
            result = prior
        results.append({k: v for k, v in prior.items() if k != 'pair'} if prior else
                       dict(status='not_started', issue=task['issue'], run=task['run']))
    receiver = PairReceiver(recovery, packet)
    completions = [recovery.progress(t['run']) or {} for t in packet['tasks']]
    dispatches = int(receiver.observe(receiver.operation) == fingerprint(receiver.task))
    counters = dict(dispatches=dispatches,
        claims=sum(bool((recovery.progress('profile:' + t['run']) or {}).get('claim')) for t in packet['tasks']),
        publications=sum(recovery.progress('queue-publication:' + t['run']) is not None for t in packet['tasks']),
        merges=sum(c.get('merge') == 'merged' for c in completions),
        closed=sum(completion_ready(c) and c['closeout']['complete'] for c in completions))
    from tools.orbita_pair_report import audit_report
    result = result | dict(packet=fingerprint(packet), pair=dict(results=results,
        audit=audit_report(packet, recovery, results),
        dispatches=dispatches, counters=counters, limits=packet['limits'],
        windows=[dict(issue=t['issue'], run=t['run'], interval=recovery.progress('orbita-window:' + t['run']))
                 for t in packet['tasks']], pair_window=recovery.progress('queue-window:' + packet['tasks'][0]['run']),
        skills_bundle=packet['skills_bundle'], night_enabled=False))
    return recovery.progress(key, result, terminal_status='stopped')
