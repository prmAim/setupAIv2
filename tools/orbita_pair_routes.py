"""Fixed write families for the pair's first task, never a general GitHub proxy."""
import re

from tools.orbita_pair_pr import PAIR_QUERY
from tools.orbita_pr_gate import READY


class PublicationRoutes:
    def __init__(self, packet, *, task=None, base=None):
        self.packet = packet
        self.task = task or packet['tasks'][0]
        self.revision, self.tree = base or (packet['initial_revision'], packet['initial_tree'])
        self.prefix = 'repos/' + packet['repository'] + '/'
        self.branch = 'setupai/' + str(self.task['issue']) + '-' + self.task['run']
        self.pr = None

    def allows(self, method, path, payload):
        p = self.packet
        if method == 'GET':
            return path.startswith(self.prefix) and payload is None
        if not isinstance(payload, dict):
            return False
        if path == 'graphql' and method == 'POST':
            if payload.get('query') == PAIR_QUERY:
                variables = payload.get('variables', {})
                return (set(variables) == {'number'} and type(variables['number']) is int
                        and variables['number'] > 0)
            return (self.pr is not None and payload == dict(query=READY, variables=dict(id=self.pr['id'])))
        if path == self.prefix + 'git/trees' and method == 'POST':
            rows = payload.get('tree')
            return (set(payload) == {'base_tree', 'tree'} and payload['base_tree'] == self.tree
                and isinstance(rows, list) and bool(rows) and all(isinstance(r, dict)
                    and set(r) == {'path', 'mode', 'type', 'content'}
                    and r['path'] in self.task['profile']['writable_files']
                    and r['mode'] == '100644' and r['type'] == 'blob' and isinstance(r['content'], str)
                    for r in rows) and len({r['path'] for r in rows}) == len(rows))
        if path == self.prefix + 'git/commits' and method == 'POST':
            from tools.draft_github import draft_commit
            author = payload.get('author', {})
            return (isinstance(author, dict) and isinstance(author.get('date'), str)
                and isinstance(payload.get('tree'), str) and re.fullmatch('[a-f0-9]{40}', payload['tree'])
                and payload == draft_commit(self.revision, payload['tree'], self.task['run'], author['date']))
        if path == self.prefix + 'git/refs' and method == 'POST':
            return (set(payload) == {'ref', 'sha'} and payload['ref'] == 'refs/heads/' + self.branch
                    and isinstance(payload['sha'], str) and re.fullmatch('[a-f0-9]{40}', payload['sha']))
        if path == self.prefix + 'pulls' and method == 'POST':
            return (set(payload) == {'head', 'base', 'draft', 'maintainer_can_modify', 'title', 'body'}
                and payload['head'] == self.branch and payload['base'] == 'main' and payload['draft'] is True
                and payload['maintainer_can_modify'] is False and payload['title'] == 'Draft for issue ' + str(self.task['issue'])
                and isinstance(payload['body'], str))
        return (self.pr is not None and method == 'PUT'
                and path == self.prefix + 'pulls/' + str(self.pr['number']) + '/merge'
                and payload == dict(sha=self.pr['headRefOid'], merge_method='merge'))

    def observe(self, method, path, payload, response):
        if method == 'POST' and path == 'graphql' and payload.get('query') == PAIR_QUERY:
            repo = response.get('data', {}).get('repository', {})
            pr = repo.get('pullRequest') or {}
            if (repo.get('nameWithOwner') == self.packet['repository']
                    and pr.get('headRefName') == self.branch and pr.get('baseRefName') == 'main'
                    and (pr.get('author') or {}).get('databaseId') == self.packet['owner']):
                self.pr = pr
