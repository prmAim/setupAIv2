"""Complete the reviewed unchanged first task; no publisher or next-task port."""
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
from tools import orbita_pilot_worker as clock


def complete_unchanged(packet, recovery, ports, guard, result):
    # Match ProfileCycle's serialization contract before journaled closeout.
    with locked(Path(recovery.path).parent / 'execution'):
        return _complete_unchanged(packet, recovery, ports, guard, result)


def _complete_unchanged(packet, recovery, ports, guard, result):
    run = packet['tasks'][0]['run']
    key = 'queue-completion-result:' + run
    guard()
    goal = ports.candidate['goal']
    candidate, receipt = result['candidate'], result['evidence']
    if (candidate['head'] != packet['initial_revision'] or candidate['tree'] != packet['initial_tree']
            or candidate['changed_paths'] or receipt['binding'].get('main_sha') != candidate['head']
            or goal['criteria'] != [r['criterion'] for r in matrix(20)]
            or not all(r['met'] is True for r in receipt['evidence'].values())
            or not valid_review(receipt, recovery.progress('queue-candidate-review:' + run + ':' + candidate['tree']))):
        raise ScopeStop('queue_unchanged_result_unconfirmed')
    saved = recovery.initial_progress(key, result)
    if saved != result:
        raise ScopeStop('queue_completion_result_changed')
    window = QueueWindow(recovery, packet, run, repository=packet['repository'])
    expected = dict(repository=packet['repository'], issue_number=20, head=candidate['head'],
                    tree=candidate['tree'], base='main', goal=fingerprint(goal))

    def request(method, path, payload=None):
        guard()
        return ports.completion.request(method, path, payload)

    ci = TimedCI(MainCI(packet['repository'], {int(k): v for k, v in packet['main_ci'].items()},
                       lambda path: request('GET', path)), window)
    remote = GitHubIssueCloseout(goal, issue_node_id=packet['tasks'][0]['node_id'],
        body=ports.candidate['issue_body'], checked=[], owner=packet['owner'],
        claim_id=candidate['claim']['claim_id'], request=request, recovery=recovery)

    class Closeout:
        def finish(self, recovery, identity, progress):
            progress['result_verification'] = dict(receipt=receipt, review=result['review'])
            def allowed():
                guard()
                if ci.observe(expected['head'], 'main') != progress['main_ci']:
                    raise ScopeStop('queue_completion_ci_changed')
                return guard()
            return IssueCloseout(goal, receipt['evidence'], remote, allowed, owner=packet['owner']).finish(
                recovery, identity, progress)

    progress = finish_cycle(recovery, run, expected, None, lambda _: guard(), [], budget=1,
        ci=ci, now=clock._now(), timeout=packet['limits']['ci_seconds_per_task'],
        closeout=Closeout(), no_changes=True)
    if progress['next_action'] == 'wait_main_ci':
        return result | dict(status='waiting_ci', completion=progress)
    if not completion_ready(progress):
        raise ScopeStop(progress.get('stop_reason') or 'queue_completion_unconfirmed')
    return result | dict(status='completed', completion=progress, closed_stages=['publication', 'handoff'])
