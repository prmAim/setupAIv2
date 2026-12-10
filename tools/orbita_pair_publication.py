"""Pair publication using the existing scoped profile and durable draft journal."""
import base64
from pathlib import Path
from types import SimpleNamespace

from tools.claim_issue import locked
from tools.cycle_recovery import canonical, fingerprint
from tools.draft import Draft
from tools.draft_github import GitHubDrafts, draft_commit_id
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_queue_publication import QueuePublicationProfile
from tools.orbita_queue_window import QueueWindow


def complete_changed(packet, recovery, ports, guard, result):
    with locked(Path(recovery.path).parent / 'execution'):
        return _complete_changed(packet, recovery, ports, guard, result)


def _complete_changed(packet, recovery, ports, guard, result):
    from tools.orbita_operator_packet import task_for
    from tools.orbita_operator_adapters import task_base
    task = task_for(packet, ports.candidate['goal']['issue_number'])
    run = task['run']
    revision, base_tree = task_base(packet, task, recovery)
    candidate = result['candidate']
    guard()
    from tools.orbita_pair_evidence import valid_review
    from tools.orbita_queue_evidence import matrix
    if (not candidate['changed_paths'] or candidate['head'] == revision
            or ports.candidate['goal']['criteria'] != [r['criterion'] for r in matrix(task['issue'])]
            or not all(r['met'] is True for r in result['evidence']['evidence'].values())
            or not valid_review(result['evidence'], recovery.progress(
                'queue-candidate-review:' + run + ':' + candidate['tree']))):
        raise ScopeStop('queue_publication_binding_changed')
    if recovery.initial_progress('queue-completion-result:' + run, result) != result:
        raise ScopeStop('queue_completion_result_changed')
    profile = QueuePublicationProfile(revision, base_tree, canonical(packet), packet['runner_image'], task['issue'])
    package = recovery.read(run + ':candidate:' + candidate['tree'])
    files = {p: base64.b64decode(b, validate=True) for p, b in package['files'].items()}
    if package['goal'] != ports.candidate['goal']:
        raise ScopeStop('queue_publication_binding_changed')
    window = QueueWindow(recovery, packet, run, repository=packet['repository'])
    def request(method, path, payload=None):
        guard()
        answer = ports.publication.request(method, path, payload)
        guard()
        prefix = 'repos/' + packet['repository'] + '/git/commits'
        if method == 'GET' and path == prefix + '/' + profile.revision:
            if draft_commit_id(profile.revision, candidate['tree'], run, answer['committer']['date']) != candidate['head']:
                raise ScopeStop('queue_publication_binding_changed')
        if method == 'POST' and path == prefix and answer['sha'] != candidate['head']:
            raise ScopeStop('queue_publication_binding_changed')
        return answer
    publisher = GitHubDrafts(profile, None, None, request=request)
    draft = Draft(profile, None, None, None, publisher, Path(recovery.path).parent / 'pair-draft.sqlite')
    engineering = dict(tree=candidate['tree'], pr_body='Pair task #' + str(task['issue']) + '; candidate ' + candidate['head'],
        checks=[dict(evidence=dict(full=result['it']['checks'] | dict(context=result['it']['context'])))])
    draft = draft.with_candidate(ports.candidate['baseline'], files, package['modes'], engineering)
    def authorize(*args):
        guard()
        if args and args[0] is not None:
            window.begin_ci('pr', candidate['head'])
        return True
    key = 'queue-publication:' + run
    saved = recovery.progress(key)
    if saved is None:
        report = draft(candidate['claim'], ports.candidate['goal'], authorize)
        if report['status'] != 'draft':
            raise ScopeStop('queue_publication_' + report['status'])
        if report['head'] != candidate['head'] or report['tree'] != candidate['tree']:
            raise ScopeStop('queue_publication_binding_changed')
        expected = dict(repository=packet['repository'], issue_number=task['issue'],
            pr=int(report['pr'].rsplit('/', 1)[1]), head=candidate['head'], tree=candidate['tree'],
            base='main', goal=fingerprint(ports.candidate['goal']))
        saved = recovery.initial_progress(key, dict(report=report, expected=expected))
    expected = saved['expected']
    from tools.orbita_pair_pr import PairPublishedPR
    from tools.orbita_pair_provider import PairEngineeringRole
    from tools.orbita_pr_gate import OrbitaMergeGate
    project = SimpleNamespace(draft=draft, baseline=ports.candidate['baseline'], files=lambda: files,
        file_modes=package['modes'], role=PairEngineeringRole(ports.candidate['bundle'], guard),
        published_pr=PairPublishedPR(packet, request, task=task, revision=revision))
    gate = OrbitaMergeGate(project, recovery, run, expected, ports.candidate['goal'], lambda _: guard())
    def reviewed():
        row = window.observe('pr', expected['head'], gate.review, lambda r: r['ci_passed'])
        return row['ci_passed'] and row['github_gate'] == 'ready'
    if not recovery.effect_reserved(run + ':merge', fingerprint(expected)) and not reviewed():
        return result | dict(status='waiting_review', publication=saved['report'])
    class Merge:
        def observe(self, bound):
            return gate.observe(bound)
        def merge(self, bound):
            guard()
            window.begin_ci('main')
            return gate.merge(bound)
    from tools.orbita_pair_closeout import finish_result
    return finish_result(packet, recovery, ports, guard, result, expected, remote=Merge(),
                         recheck=lambda bound: bound == expected and guard() and reviewed())
