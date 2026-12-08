"""Read confirmed task results without reopening their execution windows."""
from pathlib import Path
from tools.claim_issue import claim_record_path
from tools.cycle_recovery import completion_ready, result_review_ready
from tools.orbita_operator_queue import ScopeStop


def verify_saved_bindings(recovery, packet):
    """Check existing receipts before assembly can initialize missing records."""
    for task in packet['tasks']:
        run = task['run']
        saved = recovery.progress('profile:' + run) or {}
        if 'claim' in saved:
            claim = saved['claim']
            marker = claim_record_path(Path(recovery.path).parent / 'claims', claim['number'],
                                      claim['run_id'], claim['owner'], claim['claim_id'])
            if not marker.is_file() or marker.is_symlink():
                raise ScopeStop('queue_claim_marker_missing')
        if 'claim_profile' in saved:
            if (recovery.progress('queue-profile:' + run) != saved['claim_profile']
                    or saved.get('claim') != saved['claim_profile']['claim']
                    or recovery.progress('queue-candidate:' + run) is None
                    or recovery.progress('queue-adapter:' + run) !=
                       dict(approval=saved['binding']['orbita_approval'])):
                raise ScopeStop('queue_completed_binding_changed')


def completed_task(cycle):
    project, recovery = cycle.project, cycle.recovery
    window = project.queue_window
    stopped = recovery.progress(window.key + ':stop')
    if stopped is not None:
        raise ScopeStop(stopped['reason'])
    run = window.run
    saved = recovery.progress('profile:' + run) or {}
    completion = recovery.progress(run) or {}
    if completion.get('next_action') not in ('dispatched', 'closeout_confirmed'):
        return None
    if project.next_enabled and completion.get('next_action') != 'dispatched':
        # Closeout is confirmed, but the common controller must still reconcile
        # the assignment/dispatch intent under its original remaining budget.
        return None
    if not completion_ready(completion) or not completion['closeout']['complete']:
        return None
    expected = completion['binding']['expected']
    claim = saved.get('claim')
    binding = saved.get('binding', {})
    receipt = recovery.progress('queue-evidence:' + run)
    review = recovery.progress('queue-result-review:' + run)
    budget = recovery.progress(window.key)
    if (saved.get('completion', completion) != completion or saved.get('expected') != expected
            or binding.get('orbita_approval') != project.approval
            or binding.get('queue_budget') != window.binding
            or binding.get('revision') != cycle.revision
            or not budget or budget.get('binding') != window.binding
            or recovery.progress(window.task.key) is None
            or recovery.progress('queue-adapter:' + run) != dict(approval=project.approval)
            or not claim or saved.get('claim_profile') != recovery.progress('queue-profile:' + run)
            or recovery.progress('queue-candidate:' + run) is None
            or not result_review_ready(receipt, review)):
        raise ScopeStop('queue_completed_binding_changed')
    project.admit(cycle, window.expected_task(), claim)
    if project.claim_profile(claim) != saved['claim_profile']:
        raise ScopeStop('queue_completed_binding_changed')
    snapshot = project.snapshot()
    if (snapshot != {key: expected[key] for key in ('head', 'tree')}
            or expected['repository'] != project.packet['repository']
            or expected['issue_number'] != window.number
            or receipt['binding']['tree'] != expected['tree']):
        raise ScopeStop('queue_completed_binding_changed')
    if completion['next_action'] == 'dispatched':
        from tools.orbita_operator_queue import confirmed_predecessor
        confirmed_predecessor(recovery, project.packet['repository'], run,
                              project.packet['tasks'][1]['run'])
    return saved | dict(completion=completion, next_action=completion['next_action'], stop_reason=None)
