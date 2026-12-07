"""Verify an already satisfied task at current main, without publication capabilities."""
from tools.cycle_closeout import IssueCloseout
from tools.cycle_recovery import finish_cycle, fingerprint
from tools.project_gate import tree_id


def finish_unchanged(controller, run, state, claim, goal, baseline, modes, authorize, save):
    project = controller.project
    expected = dict(repository=claim['repo'], issue_number=claim['number'],
        head=controller.revision, base=controller.profile['base'], goal=fingerprint(goal),
        tree=tree_id(baseline, modes))
    if state.get('expected', expected) != expected or 'publication' in state:
        return save(next_action='stop', stop_reason='binding_changed')
    save(expected=expected)

    def verify(bound):
        authorize('review')
        observed = controller.github(['--method', 'GET',
            f"repos/{expected['repository']}/git/ref/heads/{expected['base']}"])
        return (bound == expected and observed.get('ref') == 'refs/heads/' + expected['base']
                and observed.get('object', {}).get('type') == 'commit'
                and observed.get('object', {}).get('sha') == expected['head']
                and project.snapshot() == dict(head=expected['head'], tree=expected['tree'])
                and dict(project.files()) == baseline)

    class Closeout:
        def finish(self, recovery, identity, progress):
            proof = project.evidence(expected['head'])
            progress['result_verification'] = dict(receipt=recovery.progress('queue-evidence:' + run),
                                                   review=recovery.progress('queue-result-review:' + run))
            remote = project.issue_remote_for_claim(claim, goal, state['issue_identity'], recovery)
            def allowed():
                return (authorize('closeout') and verify(expected)
                        and project.ci.observe(expected['head'], expected['base']) == progress['main_ci'])
            return IssueCloseout(goal, proof, remote, allowed, owner=controller.owner).finish(
                recovery, identity, progress)

    completion = finish_cycle(controller.recovery, run, expected, None, verify, [],
        budget=controller.policy['budget'], ci=project.ci, closeout=Closeout(), no_changes=True)
    save(completion=completion)
    if completion['next_action'] == 'stop':
        project.queue_window.stop(completion.get('stop_reason') or 'queue_completion_unconfirmed')
    if completion['next_action'] == 'closeout_confirmed' and not completion['closeout']['complete']:
        project.queue_window.stop('queue_criteria_incomplete')
    return save(next_action=completion['next_action'], stop_reason=completion.get('stop_reason'))
