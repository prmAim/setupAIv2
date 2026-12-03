"""Offline process deaths after each Issue effect and before terminal reporting."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from tools.cycle_ci import MainCI
from tools.cycle_closeout import IssueCloseout
from tools.cycle_recovery import Recovery, canonical, fingerprint, finish_cycle
from tools.verify_deerflow_resume import require

SHA = 'e' * 40
GOAL = dict(repository='fixture/orbita', issue_number=1, revision='criteria-v1', criteria=['addition', 'regression'])
EXPECTED = dict(repository=GOAL['repository'], issue_number=1, pr=7, head='c' * 40,
                tree='d' * 40, base='main', goal=fingerprint(GOAL))
EVIDENCE = {name: dict(met=True, sha=SHA, urls=['https://example.invalid/check/' + name], remainder='')
            for name in GOAL['criteria']}


class IssueRemote:
    """Durable fixture server for conditional and journaled transports."""

    def __init__(self, path, crash=None, *, journaled=False):
        self.path, self.crash = path, crash
        self.journaled_writes = journaled
        self.conditional_writes = not journaled
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS issue (id INTEGER PRIMARY KEY, payload TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS receipts (operation TEXT PRIMARY KEY, payload TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS requests (kind TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS effects (kind TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS comments (body TEXT)')
            issue = dict(repository=GOAL['repository'], issue_number=1, revision=GOAL['revision'],
                criteria=GOAL['criteria'], checked=[], state='open', state_reason=None, main_sha=SHA,
                version=1, body='Preserve owner text', url='https://github.com/fixture/orbita/issues/1')
            db.execute('INSERT OR IGNORE INTO issue VALUES (1,?)', (canonical(issue),))

    def read(self, goal):
        with closing(sqlite3.connect(self.path)) as db:
            return json.loads(db.execute('SELECT payload FROM issue WHERE id=1').fetchone()[0])

    def find(self, operation):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT payload FROM receipts WHERE operation=?', (operation,)).fetchone()
        return json.loads(row[0]) if row else None

    def report_comments(self, goal):
        with closing(sqlite3.connect(self.path)) as db:
            return [dict(id=i, user=dict(id=123), body=b)
                    for i, b in db.execute('SELECT rowid, body FROM comments')]

    def apply(self, kind, operation, binding, expected, payload):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            issue = json.loads(db.execute('SELECT payload FROM issue WHERE id=1').fetchone()[0])
            if self.conditional_writes and any(issue[key] != value for key, value in expected.items()):
                raise ValueError('fixture conditional conflict')
            db.execute('INSERT INTO requests VALUES (?)', (kind,))
            if kind == 'comment':
                db.execute('INSERT INTO comments VALUES (?)', (payload['body'],))
            elif kind == 'close':
                issue.update(state='closed', state_reason='completed')
            else:
                raise ValueError('unknown fixture action')
            issue['version'] += 1
            db.execute('UPDATE issue SET payload=? WHERE id=1', (canonical(issue),))
            if not self.journaled_writes or kind != 'comment':
                db.execute('INSERT INTO receipts VALUES (?,?)',
                    (operation, canonical(dict(binding=binding, version=issue['version'], url=issue['url']))))
            db.execute('INSERT INTO effects VALUES (?)', (kind,))
        if self.crash == kind:
            os._exit(85)

    def counts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {table: db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                    for table in ('requests', 'effects', 'comments')}


def worker(root, crash, verify):
    journaled = crash == 'journaled-comment'
    remote = IssueRemote(root / 'remote.sqlite', None if verify else ('comment' if journaled else crash),
                         journaled=journaled)
    recovery = Recovery(root / 'controller.sqlite')

    class Merged:
        def observe(self, expected):
            return EXPECTED | dict(merged=True, merge_commit=SHA)
        def merge(self, expected):
            raise AssertionError('already merged')

    def request(path):
        row = dict(id=1, workflow_id=10, path='.github/workflows/ci.yml',
            repository={'full_name': GOAL['repository']}, head_branch='main', head_sha=SHA,
            event='push', run_attempt=1, status='completed', conclusion='success',
            html_url='https://github.com/fixture/orbita/actions/runs/1')
        return dict(total_count=1, workflow_runs=[row]) if '?' in path else row

    result = finish_cycle(recovery, 'run', EXPECTED, Merged(), lambda _: True, [], budget=1, now=10,
        ci=MainCI(GOAL['repository'], {10: '.github/workflows/ci.yml'}, request),
        closeout=IssueCloseout(GOAL, EVIDENCE, remote, lambda: True, owner=123))
    require(result['next_action'] == 'closeout_confirmed', 'closeout not confirmed')
    require(result['closeout']['readback']['body'] == 'Preserve owner text', 'owner text changed')
    if not verify:
        require(crash == 'readback', 'effect crash not reached')
        os._exit(86)
    require(remote.counts() == dict(requests=2, effects=2, comments=1), 'duplicate remote effects')
    require(recovery.progress('run') == result, 'readback not saved')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    scenarios = ('comment', 'close', 'readback', 'journaled-comment')
    parser.add_argument('--crash', choices=scenarios)
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    if args.root:
        worker(args.root, args.crash, args.verify)
        return
    with tempfile.TemporaryDirectory(prefix='closeout-') as folder:
        for crash in scenarios:
            root = Path(folder) / crash
            root.mkdir()
            for verify, expected in [(False, 86 if crash == 'readback' else 85), (True, 0)]:
                command = [sys.executable, '-B', '-m', 'tools.verify_cycle_closeout',
                    '--root', str(root), '--crash', crash] + (['--verify'] if verify else [])
                result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                require(result.returncode == expected, f'{crash}/{verify}: {result.stderr[-3000:]}')
    print(json.dumps(dict(status='passed', processes=2 * len(scenarios), scenarios=len(scenarios),
                         requests_per_scenario=2, effects_per_scenario=2, comments_per_scenario=1, live_calls=0)))


if __name__ == '__main__':
    main()
