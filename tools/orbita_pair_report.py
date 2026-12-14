"""Read-only audit projection of durable pair receipts, never an authorization.

Missing receipts remain null. Role output, prompts, source files and operator
credentials are deliberately excluded from the projection.
"""
from tools.cycle_recovery import fingerprint
from tools import orbita_pilot_worker as clock


def role_receipt(artifact):
    if not artifact:
        return None
    return {k: artifact[k] for k in ('role', 'skill', 'skill_digest', 'context_digest', 'head')
            if k in artifact} | dict(receipt_digest=fingerprint(artifact))


def audit_report(packet, recovery, results):
    limits = packet['limits']
    binding = dict(packet=fingerprint(packet), repository=packet['repository'],
                   runs=[t['run'] for t in packet['tasks']])
    pair_window = recovery.progress('queue-window:' + packet['tasks'][0]['run'])
    policy_matches = isinstance(pair_window, dict) and pair_window.get('binding') == binding
    now = domain = None
    if policy_matches:
        try:
            now, domain = clock._now(), clock._clock_id()
        except (OSError, AttributeError, StopIteration):
            pass  # A historical readback may lack the original Linux clock.

    def remaining(interval, seconds):
        if now is None or not isinstance(interval, dict) or interval.get('boot') != domain:
            return None
        start = interval.get('start')
        if type(start) not in (int, float) or not 0 <= start <= now:
            return None
        return max(0, start + seconds - now)

    tasks = []
    for task, result in zip(packet['tasks'], results, strict=True):
        run = task['run']
        interval = recovery.progress('orbita-window:' + run)
        ci = recovery.progress('orbita-window:' + run + ':ci')
        checkpoint = recovery.progress('engineering:' + run + ':before-it') or {}
        records = checkpoint.get('records', {})
        roles = {name: role_receipt(row.get('result')) for name, row in records.items()
                 if name in ('plan', 'implement') or name.startswith('correction:') and not name.endswith(':base')}
        candidate = result.get('candidate', {})
        review = recovery.progress('queue-candidate-review:' + run + ':' + candidate.get('tree', ''))
        roles['review-result'] = role_receipt(review.get('response')) if review else None
        roles['review-published'] = role_receipt(recovery.progress(run + ':published-review'))
        implementation_count = sum(recovery.effect_reserved('orbita-window:' + run + ':implementation:' + str(i),
            fingerprint(binding))
            for i in range(limits['implementations_per_task'] + limits['repairs_per_task']))
        completion = recovery.progress(run) or {}
        closeout = completion.get('closeout')
        readback = (closeout or {}).get('readback', {})
        it = result.get('it', {})
        task_left = remaining(interval, limits['seconds_per_task'])
        ci_left = None
        if task_left is not None:
            try:
                ci_left = max(0, clock.ci_remaining_seconds(ci, interval['start'], now))
            except (clock.PilotStop, KeyError, TypeError):
                pass  # An untrusted interval cannot establish a remaining budget.
        tasks.append(dict(issue=task['issue'], node_id=task['node_id'], body_sha256=task['body_sha256'],
            run=run, profile_digest=fingerprint(task['profile']), status=result['status'],
            head=candidate.get('head'), tree=candidate.get('tree'), candidate_binding=candidate.get('binding'),
            it_binding=it.get('binding'), it_grant=it.get('grant'), it_review=role_receipt(it.get('review')),
            roles=roles, outcome=completion.get('outcome'), main_ci=completion.get('main_ci'),
            closeout=dict(complete=closeout['complete'], readback={k: readback[k] for k in
                ('repository', 'issue_number', 'revision', 'main_sha', 'state', 'state_reason', 'url', 'version')
                if k in readback}, receipt_digest=fingerprint(closeout)) if closeout else None,
            interval=interval, ci_interval=ci, remaining_seconds=task_left, ci_remaining_seconds=ci_left,
            implementations_used=implementation_count,
            implementations_remaining=limits['implementations_per_task'] + limits['repairs_per_task'] - implementation_count))
    return dict(repository=packet['repository'], packet=fingerprint(packet), operator_commit=packet['operator_commit'],
        skills_bundle=packet['skills_bundle'], clock=domain, observed_at=now,
        pair_remaining_seconds=remaining(pair_window, limits['total_seconds']), tasks=tasks)
