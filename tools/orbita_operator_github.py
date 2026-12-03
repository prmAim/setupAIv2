"""Adapt the selection controller's fixed reads to the worker's GitHub HTTPS transport."""
from pathlib import Path

from tools.claim_issue import ForeignComment
from tools.draft_orbita import OrbitaProfile
from tools.select_issue import Diagnostic, pages


class OperatorGitHub:
    def __init__(self, request, owner):
        self.request = request
        self.owner = owner
        self.repo = 'repos/' + OrbitaProfile.repo

    def read(self, args):
        if args[:3] == ['graphql', '--paginate', '--slurp']:
            query = Path(__file__).with_name('issue_timeline.graphql').read_text(encoding='utf-8')
            prefix = ['graphql', '--paginate', '--slurp', '-f', 'query=' + query,
                      '-f', 'owner=prmAim', '-f', 'repo=orbita', '-F']
            if args[:-1] != prefix or not args[-1].startswith('number='):
                raise Diagnostic('unexpected timeline request')
            variables = dict(owner='prmAim', repo='orbita', number=int(args[-1][7:]))
            result, cursors = [], set()
            while True:
                page = self.request('POST', 'graphql', dict(query=query, variables=dict(variables)))
                if page.get('errors'):
                    raise Diagnostic('incomplete issue timeline')
                result.append(page)
                info = page['data']['repository']['issue']['timelineItems']['pageInfo']
                if info['hasNextPage'] is False:
                    return result
                cursor = info['endCursor']
                if info['hasNextPage'] is not True or not cursor or cursor in cursors:
                    raise Diagnostic('invalid timeline cursor')
                cursors.add(cursor)
                variables['endCursor'] = cursor
        path = args[-1]
        if path != self.repo and not path.startswith(self.repo + '/'):
            raise Diagnostic('unexpected repository')
        if args[:-1] == ['--method', 'GET']:
            return self.request('GET', path)
        if args[:-1] != ['--method', 'GET', '--paginate', '--slurp'] or 'per_page=100' not in path:
            raise Diagnostic('unexpected selection request')
        result = []
        while True:
            page = self.request('GET', path + '&page=' + str(len(result) + 1))
            if not isinstance(page, list) or len(page) > 100:
                raise Diagnostic('invalid collection')
            result.append(page)
            if len(page) < 100:
                return result

    def claim(self, repository, number, body):
        if repository != OrbitaProfile.repo or number != 64:
            raise Diagnostic('unexpected claim target')
        path = self.repo + '/issues/64/comments'
        for row in pages(self.read, path + '?per_page=100'):
            if row['user']['id'] != self.owner:
                raise ForeignComment(row['id'])
        return self.request('POST', path, dict(body=body))
