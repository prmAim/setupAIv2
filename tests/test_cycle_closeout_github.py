"""GitHub closeout through finish_cycle with a network-free REST transport."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

from tests.test_cycle_closeout import GOAL, MERGE_SHA, complete
from tools.cycle_closeout_github import GitHubIssueCloseout
from tools.cycle_recovery import Recovery


class Crash(BaseException):
    pass


class API:
    path = 'repos/fixture/orbita/issues/1'

    def __init__(self):
        self.issue = dict(number=1, node_id='issue-1', repository_url='https://api.github.com/repos/fixture/orbita',
                          body='Owner checklist', updated_at='2026-12-01T00:00:00Z', state='open', state_reason=None)
        self.rows = [self.comment(i, 'discussion') for i in range(1, 101)]
        self.writes = []
        self.pages = []

    def comment(self, i, body, owner=123):
        return dict(id=i, issue_url='https://api.github.com/'+self.path, user=dict(id=owner), body=body)

    def request(self, method, path, payload=None):
        if method == 'GET':
            if path == self.path:
                return self.issue | dict(comments=len(self.rows))
            if path == 'repos/fixture/orbita/git/ref/heads/main':
                return dict(ref='refs/heads/main', object=dict(type='commit', sha=MERGE_SHA))
            if path.startswith(self.path + '/comments?per_page=100&page='):
                page = int(path.split('=')[-1])
                self.pages.append(page)
                return self.rows[100*(page-1):100*page]
        elif method == 'POST' and path == self.path + '/comments':
            self.writes.append('POST')
            self.rows.append(self.comment(101, payload['body']))
            raise Crash()
        elif method == 'PATCH' and path == self.path:
            self.writes.append('PATCH')
            self.issue.update(payload)
            return self.issue | dict(comments=len(self.rows))
        raise AssertionError((method, path))

    def adapter(self, path):
        return GitHubIssueCloseout(GOAL, issue_node_id='issue-1', body='Owner checklist',
                                   checked=[], owner=123, claim_id=100, request=self.request,
                                   recovery=Recovery(path))


class GitHubCloseoutTests(unittest.TestCase):
    def test_two_processes_share_intent_and_remote_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = [sys.executable, '-B', '-m', 'tests.test_cycle_closeout_github', tmp]
            for phase, code in [('publish', 85), ('resume', 0)]:
                run = subprocess.run([*command, phase], capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, code, run.stderr)
            self.assertEqual(json.loads((Path(tmp) / 'effects.json').read_text()), ['POST', 'PATCH'])

    def test_lost_post_recovered_from_page_two_in_fresh_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            api = API()
            with self.assertRaises(Crash):
                complete(path, api.adapter(path))
            api.pages.clear()
            for _ in range(2):
                self.assertEqual(complete(path, api.adapter(path))['next_action'], 'closeout_confirmed')
            self.assertIn(2, api.pages)
            self.assertEqual(api.writes, ['POST', 'PATCH'])

    def test_two_markers_on_page_two_prevent_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            api = API()
            with self.assertRaises(Crash):
                complete(path, api.adapter(path))
            api.rows.append(api.comment(102, api.rows[-1]['body']))
            self.assertEqual(complete(path, api.adapter(path))['stop_reason'], 'report_unconfirmed')
            self.assertEqual(api.writes, ['POST'])

    def test_edit_on_first_page_while_reading_second_stops_patch(self):
        class Edit(API):
            changed = False

            def request(self, method, path, payload=None):
                data = super().request(method, path, payload)
                if path.endswith('&page=2') and not self.changed:
                    self.rows[0] = self.comment(1, 'concurrent edit')
                    self.changed = True
                return data

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            api = Edit()
            with self.assertRaises(Crash):
                complete(path, api.adapter(path))
            self.assertEqual(complete(path, api.adapter(path))['stop_reason'], 'discussion_changed')
            self.assertEqual(api.writes, ['POST'])

    def test_edited_preclaim_comment_cannot_prove_reserved_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            api = API()
            with self.assertRaises(Crash):
                complete(path, api.adapter(path))
            report = api.rows.pop()
            api.rows[0] = api.comment(1, report['body'])
            self.assertEqual(complete(path, api.adapter(path))['stop_reason'], 'report_unconfirmed')
            self.assertEqual(api.writes, ['POST'])

    def test_closed_state_without_acknowledged_patch_never_proves_close(self):
        class LostPatch(API):
            def request(self, method, path, payload=None):
                data = super().request(method, path, payload)
                if method == 'PATCH':
                    raise TimeoutError()
                return data

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            api = LostPatch()
            with self.assertRaises(Crash):
                complete(path, api.adapter(path))
            for _ in range(2):
                self.assertEqual(complete(path, api.adapter(path))['next_action'], 'stop')
            self.assertEqual(api.writes, ['POST', 'PATCH'])


if __name__ == '__main__':
    folder, phase = Path(sys.argv[1]), sys.argv[2]
    path = folder / 'controller.sqlite'
    api = API()
    snapshot = folder / 'remote.json'
    effects = folder / 'effects.json'
    if phase == 'publish':
        try:
            complete(path, api.adapter(path))
        except Crash:
            snapshot.write_text(json.dumps(api.rows))
            effects.write_text(json.dumps(api.writes))
            os._exit(85)
        raise AssertionError('did not reach POST')
    api.rows = json.loads(snapshot.read_text())
    api.writes = json.loads(effects.read_text())
    result = complete(path, api.adapter(path))
    assert result['next_action'] == 'closeout_confirmed' and 2 in api.pages
    effects.write_text(json.dumps(api.writes))
