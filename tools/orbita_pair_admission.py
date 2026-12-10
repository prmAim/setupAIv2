"""Trusted pair entry with separately guarded candidate, IT and completion stages."""
from hashlib import sha256
import json
import math

from tools.cycle_recovery import Recovery, fingerprint, canonical
from tools.orbita_operator_packet import validate
from tools.orbita_operator_queue import ScopeStop
from tools import orbita_pilot_worker as pilot
from tools.orbita_queue_window import QueueWindow
from tools.select_issue import Diagnostic, ineligibility


def operator_identity(packet):
    return {k: packet[k] for k in ('operator_commit', 'runtime_image', 'skills_bundle',
                                  'runner_image', 'engine_image', 'engine_images')}


def read_sources(packet, github):
    """Fresh reads, including the selector's complete provenance and comments."""
    reads = []
    def observed(args):
        response = github(args)
        # Copy at observation time: a transport must not mutate earlier evidence.
        response = json.loads(canonical(response))
        reads.append(dict(request=args, response=response))
        return response
    prefix = 'repos/' + packet['repository']
    repo = observed(['--method', 'GET', prefix])
    main = observed(['--method', 'GET', prefix + '/commits/main'])
    if (repo['id'] != packet['repository_id'] or repo['full_name'] != packet['repository']
            or main['sha'] != packet['initial_revision']
            or main['commit']['tree']['sha'] != packet['initial_tree']):
        raise ScopeStop('queue_source_base_changed')
    bodies = []
    for task in packet['tasks']:
        row = observed(['--method', 'GET', prefix + '/issues/' + str(task['issue'])])
        if row['number'] != task['issue'] or row['node_id'] != task['node_id'] or not isinstance(row['body'], str):
            raise ScopeStop('queue_source_identity_changed')
        predecessor = dict(number=20, node_id=packet['tasks'][0]['node_id']) if task['issue'] == 21 else None
        reason = ineligibility(observed, packet['repository'], row, [packet['owner']],
                               pending_predecessor=predecessor)
        if reason:
            raise ScopeStop('queue_source_ineligible')
        bodies.append(sha256(row['body'].encode()).hexdigest())
    if observed(['--method', 'GET', prefix + '/commits/main']) != main:
        raise ScopeStop('queue_source_base_changed')
    return dict(reads=reads, bodies=bodies)


def check_permission(packet, permission):
    if permission is None:
        raise ScopeStop('queue_launch_permission_missing')
    if (set(permission) != {'schema', 'authorized', 'owner', 'packet', 'clock', 'starts_at', 'expires_at', 'revoked'}
            or permission['schema'] != 1 or permission['authorized'] is not True
            or permission['revoked'] is not False or permission['owner'] != packet['owner']
            or permission['packet'] != fingerprint(packet)):
        raise ScopeStop('queue_launch_permission_invalid')
    now = pilot._now()
    start, end = permission['starts_at'], permission['expires_at']
    if (permission['clock'] != pilot._clock_id() or any(type(v) not in (int, float)
            or not math.isfinite(v) for v in (start, end, now)) or not 0 <= start <= now < end
            or end - start > packet['limits']['total_seconds']):
        raise ScopeStop('queue_launch_permission_expired')


def launch_task(packet, state, *, ports=None, advance=False):
    recovery = Recovery(state)
    active = packet['tasks'][int((recovery.progress(packet['tasks'][0]['run']) or {}).get('next_action') == 'dispatched')]
    key = 'queue-admission:' + active['run']
    digest = fingerprint(packet)
    saved = recovery.progress(key)
    if saved is not None and saved['packet'] != digest:
        return dict(status='stopped', reason='queue_admission_binding_changed', authorized=False, packet=digest)
    if saved is not None and saved['status'] == 'stopped':
        return saved
    try:
        validate(packet)
        if packet['schema'] != 2:
            raise ScopeStop('queue_live_disabled')
        if saved is not None and saved['status'] == 'completed':
            from tools.cycle_recovery import completion_ready
            completed = recovery.progress(active['run'])
            stopped = recovery.progress('queue-window:' + packet['tasks'][0]['run'] + ':stop')
            if stopped is not None:
                raise ScopeStop(stopped['reason'])
            if completed != saved.get('completion') or not completion_ready(completed):
                raise ScopeStop('queue_completion_unconfirmed')
            # Historical readback grants no new effects or next-task admission.
            if not advance or active['issue'] == 21:
                return saved
        from tools.orbita_operator_adapters import task_base
        revision, tree = task_base(packet, active, recovery)
        if ports is None:
            from tools.orbita_pair_runtime import default_pair_ports
            ports = default_pair_ports(packet, task=active, base=(revision, tree))
        permission = None if ports is None else json.loads(canonical(ports.permission()))
        check_permission(packet, permission)
        identity = operator_identity(packet)
        if ports.identity() != identity:
            raise ScopeStop('queue_operator_identity_changed')
        binding = dict(packet=digest, permission=fingerprint(permission))
        if recovery.initial_progress(key + ':binding', binding) != binding:
            raise ScopeStop('queue_admission_binding_changed')
        window = QueueWindow(recovery, packet, active['run'], repository=packet['repository'])
        previous = recovery.progress(window.key)
        if (previous is not None and previous.get('binding') != window.binding
                or previous is None and any(recovery.progress('orbita-window:' + t['run']) is not None
                                            for t in packet['tasks'])):
            raise ScopeStop('queue_admission_legacy_state')
        window.start()
        progress = recovery.progress('profile:' + active['run']) or {}
        if active['issue'] == 20 and not progress.get('claim_started'):
            sources = read_sources(packet, ports.github)
            if (fingerprint(sources) != packet['source_digest']
                    or sources['bodies'] != [task['body_sha256'] for task in packet['tasks']]):
                raise ScopeStop('queue_sources_changed')
        current = json.loads(canonical(ports.permission()))
        check_permission(packet, current)
        if current != permission:
            raise ScopeStop('queue_admission_binding_changed')
        result = dict(status='ready', packet=digest, authorized=False, context=dict(
            packet=digest, permission=fingerprint(permission), sources=packet['source_digest'],
            remaining_seconds=min(window.remaining(), permission['expires_at'] - pilot._now()),
            closed_stages=['claim', 'model', 'it', 'publication', 'handoff']))
        if getattr(ports, 'candidate', None) is not None:
            def guard():
                stopped = recovery.progress(key)
                if stopped is not None and stopped['status'] == 'stopped':
                    raise ScopeStop(stopped['reason'])
                if task_base(packet, active, recovery) != (revision, tree):
                    raise ScopeStop('queue_predecessor_unconfirmed')
                current = json.loads(canonical(ports.permission()))
                check_permission(packet, current)
                if current != permission or ports.identity() != identity:
                    raise ScopeStop('queue_admission_binding_changed')
                window.remaining()
                repo = ports.github(['--method', 'GET', 'repos/' + packet['repository']])
                if repo['id'] != packet['repository_id'] or repo['full_name'] != packet['repository']:
                    raise ScopeStop('queue_source_identity_changed')
                for task in packet['tasks']:
                    row = ports.github(['--method', 'GET', 'repos/' + packet['repository'] + '/issues/' + str(task['issue'])])
                    if (row['number'] != task['issue'] or row['node_id'] != task['node_id']
                            or row['state'] != 'open' and not (
                                row['state'] == 'closed'
                                and row.get('state_reason') == 'completed'
                                and (task['issue'] == 20 and active['issue'] == 21
                                     or close_intended(recovery, task['run'])))
                            or not isinstance(row['body'], str)
                            or sha256(row['body'].encode()).hexdigest() != task['body_sha256']):
                        raise ScopeStop('queue_source_identity_changed')
                main = ports.github(['--method', 'GET', 'repos/' + packet['repository'] + '/commits/main'])
                if (main['sha'] != revision
                        or main['commit']['tree']['sha'] != tree):
                    from tools.orbita_pair_pr import own_merged_main
                    if not own_merged_main(packet, recovery, ports, main, task=active):
                        raise ScopeStop('queue_source_base_changed')
                claim = (recovery.progress('profile:' + active['run']) or {}).get('claim')
                if claim is not None:
                    from tools.claim_issue import verify_owned_claim
                    verify_owned_claim(claim, ports.github)
                check_permission(packet, ports.permission())
                window.remaining()
                return True
            from tools.orbita_pair_candidate import run_candidate
            pending = recovery.progress('queue-completion-result:' + active['run'])
            if pending is not None:
                if pending['candidate']['changed_paths']:
                    from tools.orbita_pair_publication import complete_changed
                    result = complete_changed(packet, recovery, ports, guard, pending)
                else:
                    from tools.orbita_pair_closeout import complete_unchanged
                    result = complete_unchanged(packet, recovery, ports, guard, pending)
            else:
                result = run_candidate(packet, recovery, ports, guard, task=active)
            if advance and active['issue'] == 20 and result['status'] == 'completed':
                from tools.orbita_pair_handoff import handoff
                result = handoff(packet, recovery, ports, guard, result)
    except (ScopeStop, pilot.PilotStop) as error:
        result = dict(status='stopped', reason=str(error), packet=digest, authorized=False)
    except (Diagnostic, OSError, ValueError, KeyError, TypeError, AttributeError):
        result = dict(status='stopped', reason='queue_admission_unconfirmed', packet=digest, authorized=False)
    if result['status'] == 'stopped':
        completed = recovery.progress(active['run'])
        if completed is not None:
            result['completion'] = completed
        from tools.orbita_pair_it import read_it_evidence
        from tools.orbita_pair_evidence import read_result_evidence
        result.update(read_it_evidence(recovery, active['run']))
        proof = read_result_evidence(recovery, active['run'])
        if proof and proof['evidence']['binding']['tree'] == result.get('candidate', {}).get('tree'):
            result.update(proof)
    return recovery.progress(key, result, terminal_status='stopped')


def launch_pair(packet, state, *, ports=None):
    """Run the sealed pair; no caller chooses or supplies the second candidate."""
    from tools.orbita_pair_handoff import continue_pair
    return continue_pair(packet, state, ports=ports)


def close_intended(recovery, run):
    """Closed input is observable only after this controller's durable close intent."""
    from tools.cycle_closeout import operation_binding
    from tools.cycle_recovery import completion_sha
    progress = recovery.progress(run) or {}
    closeout = progress.get('closeout', {})
    if 'binding' not in closeout:
        return False
    binding = operation_binding(closeout['binding'], 'close',
        dict(state='closed', state_reason='completed'), completion_sha(progress))
    return recovery.effect_reserved(run + ':closeout:close', binding)
