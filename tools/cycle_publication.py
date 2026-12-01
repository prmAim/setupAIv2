"""Trusted handoff from a DeerFlow checkpoint to the existing draft publisher.

Install under the claim execution lock; recheck must validate remote ownership.
There is deliberately no default authentication or live adapter construction.
"""
from tools.cycle_recovery import fingerprint


def publish_cycle(cycle, recovery, draft, claim, current_goal, recheck):
    package = recovery.read(claim['run_id'])
    if (cycle['run_id'] != claim['run_id'] or cycle['repository'] != claim['repo']
            or cycle['issue_number'] != claim['number']
            or cycle.get('goal_digest') != package['goal_digest']
            or fingerprint(current_goal) != package['goal_digest']
            or current_goal['repository'] != claim['repo']
            or current_goal['issue_number'] != claim['number']):
        return cycle | dict(next_action='stop', stop_reason='goal_changed')
    recheck()
    report = draft(claim, current_goal, recheck)
    passed = report['status'] == 'draft'
    if passed:
        edits, evidence = draft.recovery_artifacts(claim)
        import base64
        files = {k: base64.b64decode(v, validate=True) for k, v in package['files'].items()} | edits
        recovery.save(claim['run_id'] + ':tested', current_goal, files, evidence, 'review', modes=package['modes'])
    return cycle | dict(external_effects=[report], next_action='review' if passed else 'stop',
                        stop_reason=None if passed else report['status'])
