"""Shared exact-main CI and closeout for both reviewed outcomes of either task."""
from pathlib import Path

from tools.claim_issue import locked
from tools.cycle_ci import MainCI, TimedCI
from tools.cycle_closeout import IssueCloseout
from tools.cycle_closeout_github import GitHubIssueCloseout
from tools.cycle_recovery import fingerprint, finish_cycle, completion_ready
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_pair_evidence import valid_review
from tools.orbita_queue_evidence import matrix
from tools.orbita_queue_window import QueueWindow
from tools.orbita_operator_packet import task_for
from tools.orbita_operator_adapters import task_base
from tools import orbita_pilot_worker as clock


def complete_unchanged(packet, recovery, ports, guard, result):
    # Match ProfileCycle's serialization contract before journaled closeout.
    with locked(Path(recovery.path).parent / 'execution'):
        return _complete_unchanged(packet, recovery, ports, guard, result)


def _complete_unchanged(packet, recovery, ports, guard, result):
    task = task_for(packet, ports.candidate['goal']['issue_number'])
    run = task['run']
    revision, tree = task_base(packet, task, recovery)
    key = 'queue-completion-result:' + run
    guard()
    goal = ports.candidate['goal']
    candidate, receipt = result['candidate'], result['evidence']
    if (candidate['head'] != revision or candidate['tree'] != tree
            or candidate['changed_paths'] or receipt['binding'].get('main_sha') != candidate['head']
            or goal['criteria'] != [r['criterion'] for r in matrix(task['issue'])]
            or not all(r['met'] is True for r in receipt['evidence'].values())
            or not valid_review(receipt, recovery.progress('queue-candidate-review:' + run + ':' + candidate['tree']))):
        raise ScopeStop('queue_unchanged_result_unconfirmed')
    saved = recovery.initial_progress(key, result)
    if saved != result:
        raise ScopeStop('queue_completion_result_changed')
    expected = dict(repository=packet['repository'], issue_number=task['issue'], head=candidate['head'],
                    tree=candidate['tree'], base='main', goal=fingerprint(goal))
    return finish_result(packet, recovery, ports, guard, result, expected, no_changes=True)


def finish_result(packet, recovery, ports, guard, result, expected, *, no_changes=False, remote=None, recheck=None):
    """Shared CI and Issue closeout after either verified unchanged main or our merge."""
    task = task_for(packet, ports.candidate['goal']['issue_number'])
    run = task['run']
    goal, candidate, receipt = ports.candidate['goal'], result['candidate'], result['evidence']
    window = QueueWindow(recovery, packet, run, repository=packet['repository'])

    def request(method, path, payload=None):
        guard()
        return ports.completion.request(method, path, payload)

    ci = TimedCI(MainCI(packet['repository'], {int(k): v for k, v in packet['main_ci'].items()},
                       lambda path: request('GET', path)), window)
    issue_remote = GitHubIssueCloseout(goal, issue_node_id=task['node_id'],
        body=ports.candidate['issue_body'], checked=[], owner=packet['owner'],
        claim_id=candidate['claim']['claim_id'], request=request, recovery=recovery,
        reconcile_merged_close=not no_changes)

    class Closeout:
        def finish(self, recovery, identity, progress):
            progress['result_verification'] = dict(receipt=receipt, review=result['review'])
            def allowed():
                guard()
                from tools.cycle_recovery import completion_sha
                if ci.observe(completion_sha(progress), 'main') != progress['main_ci']:
                    raise ScopeStop('queue_completion_ci_changed')
                return guard()
            proof = receipt['evidence']
            if not no_changes:
                # The merge reader has checked both parents and the exact tested tree.
                proof = {c: row | dict(sha=progress['merge_commit']) for c, row in proof.items()}
            return IssueCloseout(goal, proof, issue_remote, allowed, owner=packet['owner']).finish(
                recovery, identity, progress)

    progress = finish_cycle(recovery, run, expected, remote, recheck or (lambda _: guard()), [], budget=1,
        ci=ci, now=clock._now(), timeout=packet['limits']['ci_seconds_per_task'],
        closeout=Closeout(), no_changes=no_changes)
    if progress['next_action'] == 'wait_main_ci':
        return result | dict(status='waiting_ci', completion=progress)
    if not completion_ready(progress):
        raise ScopeStop(progress.get('stop_reason') or 'queue_completion_unconfirmed')
    return result | dict(status='completed', completion=progress,
                         closed_stages=['publication', 'handoff'] if no_changes else ['handoff'])
