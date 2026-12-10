"""Exact first-task PR identity; the legacy #64 reader keeps its fixed scope."""
import re

from tools.orbita_operator_queue import ScopeStop
from tools.orbita_pr_gate import PublishedOrbitaPR, QUERY


PAIR_QUERY = QUERY.replace('mergedBy { login }', 'author { databaseId } mergedBy { databaseId }').replace(
    'mergeCommit { oid parents', 'mergeCommit { oid tree { oid } parents')


class PairPublishedPR(PublishedOrbitaPR):
    def __init__(self, packet, request, *, task=None, revision=None):
        super().__init__(None, transport=request)
        self.packet = packet
        self.task = task or packet['tasks'][0]
        self.revision = revision or packet['initial_revision']

    def read(self, expected, run, revision):
        packet = self.packet
        number = expected['pr']
        if (expected['repository'] != packet['repository'] or expected['issue_number'] != self.task['issue']
                or expected['base'] != 'main' or run != self.task['run']
                or revision != self.revision or type(number) is not int or number <= 0
                or not re.fullmatch('[a-f0-9]{40}', expected['head'])):
            raise ScopeStop('queue_published_pr_changed')
        repo = self.graph(PAIR_QUERY, dict(number=number))['repository']
        pr = repo['pullRequest']
        if (repo['nameWithOwner'] != packet['repository'] or pr['number'] != number
                or (pr['headRepository'] or {}).get('nameWithOwner') != packet['repository']
                or (pr['author'] or {}).get('databaseId') != packet['owner']
                or pr['headRefName'] != 'setupai/' + str(self.task['issue']) + '-' + run or pr['headRefOid'] != expected['head']
                or pr['baseRefName'] != 'main'
                or pr['commits']['nodes'] != [dict(commit=dict(oid=expected['head'], tree=dict(oid=expected['tree'])))]
                or pr['state'] != 'MERGED' and pr['baseRefOid'] != revision):
            raise ScopeStop('queue_published_pr_changed')
        if pr['state'] == 'MERGED':
            merge = pr['mergeCommit'] or {}
            if ((pr['mergedBy'] or {}).get('databaseId') != packet['owner']
                    or merge.get('parents', {}).get('nodes') != [dict(oid=revision), dict(oid=expected['head'])]
                    or merge.get('tree', {}).get('oid') != expected['tree']
                    or not isinstance(merge.get('oid'), str) or not re.fullmatch('[a-f0-9]{40}', merge['oid'])):
                raise ScopeStop('queue_merge_identity_changed')
        return pr, repo['viewerPermission']


def own_merged_main(packet, recovery, ports, main, *, task=None):
    """Accept advanced main only after our intent and authenticated exact PR readback."""
    from tools.cycle_recovery import fingerprint
    from tools.orbita_operator_adapters import task_base
    task = task or packet['tasks'][0]
    revision, _ = task_base(packet, task, recovery)
    run = task['run']
    saved = recovery.progress('queue-publication:' + run)
    if saved is None:
        return False
    expected = saved['expected']
    if not recovery.effect_reserved(run + ':merge', fingerprint(expected)):
        return False
    pr, _ = PairPublishedPR(packet, ports.publication.request, task=task, revision=revision).read(expected, run, revision)
    return (pr['state'] == 'MERGED' and main['sha'] == pr['mergeCommit']['oid']
            and main['commit']['tree']['sha'] == expected['tree'])
