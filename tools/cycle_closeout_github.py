"""IssueCloseout adapter for one operator-bound Issue. Transport is injected."""
import json
import re

from tools.claim_issue import UnstableDiscussion, check_discussion, stable_comments
from tools.cycle_closeout import CloseoutConflict, operation_binding
from tools.cycle_recovery import canonical, fingerprint, completion_sha
from tools.select_issue import REPOSITORY


class GitHubIssueCloseout:
    journaled_writes = True

    def __init__(self, goal, *, issue_node_id, body, checked, owner, claim_id, request, recovery,
                 reconcile_merged_close=False):
        repo, number = goal['repository'], goal['issue_number']
        if (not REPOSITORY.fullmatch(repo) or type(number) is not int or number <= 0
                or not isinstance(issue_node_id, str) or not issue_node_id
                or not isinstance(body, str) or not isinstance(checked, list)
                or not set(checked) <= set(goal['criteria']) or len(checked) != len(set(checked))
                or any(type(i) is not int or i <= 0 for i in (owner, claim_id))):
            raise ValueError('invalid closeout scope')
        self.goal = json.loads(canonical(goal))
        self.path = f'repos/{repo}/issues/{number}'
        self.ref = f'repos/{repo}/git/ref/heads/main'
        self.node, self.body, self.checked = issue_node_id, body, list(checked)
        self.owner, self.claim_id = owner, claim_id
        self.request, self.recovery = request, recovery
        self.reconcile_merged_close = reconcile_merged_close

    def _issue(self, row):
        if (not isinstance(row, dict) or 'pull_request' in row
                or row.get('node_id') != self.node or type(row.get('number')) is not int
                or row['number'] != self.goal['issue_number']
                or row.get('repository_url') != 'https://api.github.com/repos/' + self.goal['repository']):
            raise CloseoutConflict('issue_binding_changed')
        if row.get('body') != self.body:
            raise CloseoutConflict('issue_body_changed')
        if (row.get('state') not in ('open', 'closed') or not isinstance(row.get('updated_at'), str)
                or not row['updated_at'] or type(row.get('comments')) is not int or row['comments'] < 0):
            raise CloseoutConflict('incomplete_issue_observation')
        return row

    def read(self, goal):
        if goal != self.goal:
            raise CloseoutConflict('issue_binding_changed')
        row = self._issue(self.request('GET', self.path))
        ref = self.request('GET', self.ref)
        obj = ref['object']
        if ref['ref'] != 'refs/heads/main' or obj['type'] != 'commit' or not re.fullmatch('[0-9a-f]{40}', obj['sha']):
            raise CloseoutConflict('invalid_main_ref')
        return dict(repository=goal['repository'], issue_number=row['number'], revision=goal['revision'],
                    criteria=list(goal['criteria']), checked=list(self.checked), body=row['body'],
                    version=fingerprint([row['updated_at'], row['comments']]), main_sha=obj['sha'],
                    state=row['state'], state_reason=row['state_reason'],
                    url=f"https://github.com/{goal['repository']}/issues/{row['number']}")

    def report_comments(self, goal):
        if goal != self.goal:
            raise CloseoutConflict('issue_binding_changed')
        before = self._issue(self.request('GET', self.path))
        try:
            return stable_comments(before, lambda: self._pages(before['comments']),
                                   lambda: self._issue(self.request('GET', self.path)))
        except UnstableDiscussion:
            raise CloseoutConflict('discussion_changed') from None

    def _pages(self, count):
        rows = []
        previous = 0
        for offset in range(0, count, 100):
            page = self.request('GET', f'{self.path}/comments?per_page=100&page={offset // 100 + 1}')
            if not isinstance(page, list) or len(page) != min(100, count - offset):
                raise CloseoutConflict('incomplete_discussion')
            for row in page:
                if (type(row['id']) is not int or row['id'] <= previous
                        or row['issue_url'] != 'https://api.github.com/' + self.path
                        or not isinstance(row['body'], str)):
                    raise CloseoutConflict('incomplete_discussion')
                previous = row['id']
            rows.extend(page)
        claim = next((r for r in rows if r['id'] == self.claim_id), None)
        if not claim or type(claim['user']['id']) is not int or claim['user']['id'] != self.owner:
            raise CloseoutConflict('claim_unconfirmed')
        check_discussion(rows, self.owner, self.claim_id)
        return rows

    def _receipt_key(self, operation):
        return 'github-issue-closeout:' + fingerprint([self.path, self.node, self.claim_id, self.owner, operation])

    def find(self, operation):
        saved = self.recovery.progress(self._receipt_key(operation))
        run, separator, kind = operation.rpartition(':closeout:')
        progress = self.recovery.progress(run) if separator and kind == 'close' else None
        if saved is not None or not progress or not (progress.get('outcome') == 'no_changes'
                or self.reconcile_merged_close and progress.get('outcome') == 'merged'):
            return saved
        payload = dict(state='closed', state_reason='completed')
        binding = operation_binding(progress['closeout']['binding'], kind, payload, completion_sha(progress))
        if not self.recovery.effect_reserved(operation, binding):
            return None
        current = self.read(self.goal)
        if (current['state'], current['state_reason']) != ('closed', 'completed'):
            return None
        if current['main_sha'] != completion_sha(progress):
            raise CloseoutConflict('main_changed')
        # IssueCloseout checks the exact report before accepting this receipt.
        return self.recovery.progress(self._receipt_key(operation), dict(binding=binding, url=current['url']))

    def apply(self, kind, operation, binding, expected, payload):
        run, separator, action = operation.rpartition(':closeout:')
        if (not separator or not run or action != kind
                or not self.recovery.effect_reserved(operation, binding)):
            raise CloseoutConflict('missing_closeout_intent')
        progress = self.recovery.progress(run)
        if (not progress or progress['binding']['expected']['goal'] != fingerprint(self.goal)
                or operation_binding(progress['closeout']['binding'], kind, payload, completion_sha(progress)) != binding):
            raise CloseoutConflict('closeout_binding_changed')
        current = self.read(self.goal)
        if (set(expected) != {'repository', 'issue_number', 'version', 'main_sha', 'revision', 'state'}
                or current['state'] != 'open' or any(current[k] != v for k, v in expected.items())):
            self.report_comments(self.goal)
            raise CloseoutConflict('issue_binding_changed')
        if kind == 'comment' and set(payload) == {'body'} and isinstance(payload['body'], str):
            self.request('POST', self.path + '/comments', payload)
        elif kind == 'close' and payload == {'state': 'closed', 'state_reason': 'completed'}:
            row = self._issue(self.request('PATCH', self.path, payload))
            if (row['state'], row['state_reason']) != ('closed', 'completed'):
                raise CloseoutConflict('closeout_unconfirmed')
            self.recovery.progress(self._receipt_key(operation), dict(binding=binding, url=current['url']))
        else:
            raise CloseoutConflict('unexpected_closeout_action')
