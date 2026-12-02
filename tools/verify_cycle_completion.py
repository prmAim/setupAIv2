"""Process deaths from merge through main-CI, closeout, assignment and delivery."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from tools.cycle_recovery import Recovery, fingerprint, finish_cycle, reconcile_merge
from tools.cycle_ci import MainCI
from tools.cycle_closeout import IssueCloseout
from tools.cycle_next import NextWork
from tools.verify_cycle_closeout import GOAL, EVIDENCE, EXPECTED, IssueRemote

CANDIDATE = dict(repository='fixture/orbita', issue_number=2, ready=True)


class Remote:
    def __init__(self, path, crash=False):
        self.path, self.crash = path, crash
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS merges (head TEXT)')
    def observe(self, expected):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT head FROM merges').fetchall()
        return EXPECTED | dict(merged=bool(rows), merge_commit='e' * 40 if rows else None)
    def merge(self, expected):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO merges VALUES (?)', (expected['head'],))
        if self.crash:
            os._exit(76)
        raise ConnectionError
    def count(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT count(*) FROM merges').fetchone()[0]


class Receiver:
    def __init__(self, path, crash=False):
        self.path, self.crash = path, crash
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS inbox (operation TEXT PRIMARY KEY, binding TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS requests (operation TEXT)')
    def observe(self, operation):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT binding FROM inbox WHERE operation=?', (operation,)).fetchone()
        return row[0] if row else None
    def deliver(self, operation, task):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO requests VALUES (?)', (operation,))
            db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?)', (operation, fingerprint(task)))
        if self.crash:
            os._exit(79)
    def counts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [db.execute('SELECT count(*) FROM ' + table).fetchone()[0] for table in ('requests', 'inbox')]


def worker(root, phase):
    class CrashRecovery(Recovery):
        def next_task(self, *args, **kwargs):
            task = super().next_task(*args, **kwargs)
            if phase == 'assign':
                os._exit(87)
            return task
    recovery = CrashRecovery(root / 'controller.sqlite')
    remote = Remote(root / 'remote.sqlite', phase == 'merge')
    receiver = Receiver(root / 'receiver.sqlite', phase == 'deliver')
    if phase == 'merge':
        status = reconcile_merge(recovery, 'run:merge', EXPECTED, remote, lambda _: True)
        assert status == 'merged'
        raise AssertionError('expected process death during merge')

    def request(path):
        row = dict(id=1, workflow_id=10, path='.github/workflows/ci.yml',
            repository={'full_name': 'fixture/orbita'}, head_branch='main', head_sha='e' * 40,
            event='push', run_attempt=1, status='queued' if phase == 'waiting' else 'completed',
            conclusion=None if phase == 'waiting' else 'success',
            html_url='https://github.com/fixture/orbita/actions/runs/1')
        return dict(total_count=1, workflow_runs=[row]) if '?' in path else row

    ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, request)
    closeout = IssueCloseout(GOAL, EVIDENCE, IssueRemote(root / 'issue.sqlite'), lambda: True, owner=123)
    next_work = NextWork(lambda: dict(status='selected', repo='fixture/orbita', number=2),
                         receiver, lambda: True)
    result = finish_cycle(recovery, 'run', EXPECTED, remote, lambda _: True, [CANDIDATE],
        budget=1, ci=ci, now=10 if phase == 'waiting' else 20, timeout=30, closeout=closeout,
        next_work=None if phase in ('waiting', 'green') else next_work)
    assert result['merge_commit'] == 'e' * 40 and remote.count() == 1
    assert result['ci_deadline'] == 40
    if phase == 'waiting':
        assert result['next_action'] == 'wait_main_ci'
        os._exit(77)
    if phase == 'green':
        assert result['next_action'] == 'closeout_confirmed' and 'task' not in result
        os._exit(78)
    assert result['next_action'] == 'dispatched' and receiver.counts() == [1, 1]
    assert result['task']['issue_number'] == 2
    assert result['closeout']['readback']['state'] == 'closed'
    assert recovery.next_task('other', 'fixture/orbita', [CANDIDATE], merged=True) is None
    print(json.dumps(dict(status='passed', merge_requests=remote.count(), assigned_tasks=1,
                          delivery_requests=1, accepted_tasks=1, completion=result, live_calls=0)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker')
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    if args.worker:
        worker(args.root, args.worker)
        return
    with tempfile.TemporaryDirectory() as tmp:
        for phase, expected_code in [('merge', 76), ('waiting', 77), ('green', 78),
                                     ('assign', 87), ('deliver', 79), ('verify', 0)]:
            result = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_cycle_completion',
                '--worker', phase, '--root', tmp], capture_output=True, text=True, timeout=30)
            if result.returncode != expected_code:
                raise RuntimeError(f'{phase}: {result.returncode}: {result.stderr}')
        print(result.stdout.strip())


if __name__ == '__main__':
    main()
