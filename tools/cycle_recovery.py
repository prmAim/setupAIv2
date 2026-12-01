"""Durable, project-bound work packages. Progress never grants live permission.

The controller owns this database; candidate code must not mount it. SQLite
transactions serialize writers, including next-task assignment after a crash.
"""
from contextlib import closing
from hashlib import sha256
import base64
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def fingerprint(value):
    return sha256(canonical(value).encode()).hexdigest()


def validate_files(files):
    if not files or len(files) > 10000 or sum(map(len, files.values())) > 64 * 1024 * 1024:
        raise ValueError('invalid bundle size')
    seen = set()
    spellings = {}
    for name, data in files.items():
        path = PurePosixPath(name)
        if (not isinstance(data, bytes) or path.is_absolute() or str(path) != name
                or any(p.lower() in ('.', '..', '.git') or not re.fullmatch('[A-Za-z0-9_.-]+', p)
                       or p.endswith('.') or p.split('.')[0].upper() in
                       {'CON', 'PRN', 'AUX', 'NUL', *('COM' + str(i) for i in range(1, 10)),
                        *('LPT' + str(i) for i in range(1, 10))} for p in path.parts)
                or name.casefold() in seen):
            raise ValueError('unsafe bundle path')
        seen.add(name.casefold())
        for part in (path, *path.parents):
            spelling = str(part)
            key = spelling.casefold()
            if key in spellings and spellings[key] != spelling:
                raise ValueError('case-aliased path')
            spellings[key] = spelling
    for name in files:
        if any(str(p).casefold() in seen for p in PurePosixPath(name).parents if str(p) != '.'):
            raise ValueError('file/directory conflict')


class Recovery:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS package (run TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS effect (operation TEXT PRIMARY KEY, binding TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS handoff (run TEXT PRIMARY KEY, next TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS assigned (identity TEXT PRIMARY KEY, run TEXT UNIQUE)')
            db.execute('CREATE TABLE IF NOT EXISTS progress (run TEXT PRIMARY KEY, payload TEXT NOT NULL)')

    def progress(self, run, update=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            if update is not None:
                db.execute('INSERT INTO progress VALUES (?,?) ON CONFLICT(run) DO UPDATE SET payload=excluded.payload',
                           (run, canonical(update)))
            row = db.execute('SELECT payload FROM progress WHERE run=?', (run,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, run, goal, files, evidence, next_action, *, modes=None):
        validate_files(files)
        modes = {name: '100644' for name in files} if modes is None else modes
        if set(modes) != set(files) or any(m not in ('100644', '100755') for m in modes.values()):
            raise ValueError('invalid file modes')
        required = {'repository', 'issue_number', 'revision', 'goal', 'constraints', 'criteria', 'decisions'}
        if not required <= goal.keys() or not goal['criteria']:
            raise ValueError('incomplete goal')
        payload = dict(goal=goal, goal_digest=fingerprint(goal), evidence=evidence, modes=modes,
                       next_action=next_action, files={k: base64.b64encode(v).decode() for k, v in files.items()},
                       manifest={k: sha256(v).hexdigest() for k, v in files.items()})
        with closing(sqlite3.connect(self.path)) as db, db:
            old = db.execute('SELECT payload FROM package WHERE run=?', (run,)).fetchone()
            if old and old[0] != canonical(payload):
                raise ValueError('run package changed; new validation and run required')
            db.execute('INSERT OR IGNORE INTO package VALUES (?,?)', (run, canonical(payload)))

    def read(self, run):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT payload FROM package WHERE run=?', (run,)).fetchone()
        if row is None:
            raise ValueError('missing recovery package')
        payload = json.loads(row[0])
        if fingerprint(payload['goal']) != payload['goal_digest']:
            raise ValueError('goal changed')
        return payload

    def restore(self, run, destination):
        payload = self.read(run)
        files = {k: base64.b64decode(v, validate=True) for k, v in payload['files'].items()}
        validate_files(files)
        if {k: sha256(v).hexdigest() for k, v in files.items()} != payload['manifest']:
            raise ValueError('bundle changed')
        destination = Path(destination)
        destination.mkdir(exist_ok=False, parents=True)
        for name, data in files.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(int(payload['modes'][name], 8) & 0o777)
        return payload

    def validate(self, run, goal, files, *, modes=None):
        payload = self.read(run)
        modes = {name: '100644' for name in files} if modes is None else modes
        return (fingerprint(goal) == payload['goal_digest']
                and modes == payload['modes']
                and {k: sha256(v).hexdigest() for k, v in files.items()} == payload['manifest'])

    def reserve_effect(self, operation, binding):
        """Commit intent before I/O; an uncertain intent is never automatically retried."""
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute('SELECT binding FROM effect WHERE operation=?', (operation,)).fetchone()
            if row:
                if row[0] != binding:
                    raise ValueError('effect binding changed')
                return False
            return bool(db.execute('INSERT OR IGNORE INTO effect VALUES (?,?)', (operation, binding)).rowcount)

    def next_task(self, run, repository, candidates, *, merged):
        """Local synthetic queue only. An empty selection is durable as well."""
        if not merged:
            raise ValueError('merge not confirmed')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT next FROM handoff WHERE run=?', (run,)).fetchone()
            if row:
                return json.loads(row[0])
            selected = None
            for candidate in candidates:
                if candidate['repository'] != repository or candidate.get('ready') is not True:
                    continue
                identity = canonical([repository, candidate['issue_number']])
                if db.execute('INSERT OR IGNORE INTO assigned VALUES (?,?)', (identity, run)).rowcount:
                    selected = candidate
                    break
            db.execute('INSERT INTO handoff VALUES (?,?)', (run, canonical(selected)))
            return selected


def reconcile_merge(recovery, operation, expected, remote, recheck):
    """Injected trusted policy and remote; no default live merge adapter.

    expected binds repository, PR, head, base, goal and tested tree. The remote
    must implement a conditional merge using the expected head SHA.
    """
    def observe():
        observation = remote.observe(expected)
        if any(observation.get(k) != v for k, v in expected.items()):
            return 'binding_changed'
        if observation.get('merged') is True and observation.get('merge_commit'):
            return 'merged'
        return None
    try:
        status = observe()
    except (ConnectionError, TimeoutError):
        return 'merge_unconfirmed'
    if status:
        return status
    if not recheck(expected):
        return 'approval_revoked'
    if not recovery.reserve_effect(operation, fingerprint(expected)):
        return 'merge_unconfirmed'
    try:
        remote.merge(expected)
    except (ConnectionError, TimeoutError):
        pass
    try:
        return observe() or 'merge_unconfirmed'
    except (ConnectionError, TimeoutError):
        return 'merge_unconfirmed'


def review_ready(expected, observation, required_checks):
    """Require current-head independent review and all named successful checks.

    Authenticated observation and required check names are operator inputs, never
    model output. A checkpoint containing an old approval is insufficient.
    """
    if not required_checks or any(observation.get(k) != v for k, v in expected.items()):
        return False
    if (observation.get('draft') is not False or observation.get('state') != 'open'
            or observation.get('review_decision') != 'APPROVED'
            or observation.get('review_head') != expected['head']
            or observation.get('independent_review') is not True
            or observation.get('mergeable') is not True):
        return False
    return checks_ready(expected['head'], observation.get('checks', []), required_checks)


def checks_ready(head, checks, required_checks):
    """Shared exact-head check predicate; grants no PR or merge permission."""
    if not required_checks:
        return False
    for name in required_checks:
        matching = [c for c in checks if c.get('name') == name]
        if len(matching) != 1 or matching[0].get('head') != head or matching[0].get('status') != 'success':
            return False
    return True


def finish_cycle(recovery, run, expected, remote, recheck, candidates, *, budget):
    """Offline completion controller; all remote and policy capabilities injected."""
    if budget <= 0:
        return recovery.progress(run, dict(next_action='stop', stop_reason='budget_exhausted'))
    status = reconcile_merge(recovery, run + ':merge', expected, remote, recheck)
    recovery.progress(run, dict(next_action='select_next' if status == 'merged' else 'stop',
                               stop_reason=None if status == 'merged' else status, merge=status))
    if status != 'merged':
        return recovery.progress(run)
    next_task = recovery.next_task(run, expected['repository'], candidates, merged=True)
    return recovery.progress(run, dict(next_action='dispatch' if next_task else 'stop',
        stop_reason=None if next_task else 'queue_empty', merge='merged', task=next_task))


def dispatch_next(recovery, run, receiver):
    """Reconcile delivery before sending. Receiver must durably deduplicate key.

    A lost receipt never triggers another send; a query resolves it or stops.
    """
    progress = recovery.progress(run)
    if not progress or progress.get('next_action') not in ('dispatch', 'dispatched'):
        return progress
    task = progress['task']
    operation = run + ':dispatch'
    binding = fingerprint(task)
    try:
        receipt = receiver.observe(operation)
        if receipt is None and recovery.reserve_effect(operation, binding):
            try:
                receiver.deliver(operation, task)
            except (ConnectionError, TimeoutError):
                pass
            receipt = receiver.observe(operation)
    except (ConnectionError, TimeoutError):
        receipt = None
    if receipt == binding:
        return recovery.progress(run, progress | dict(next_action='dispatched', stop_reason=None))
    return recovery.progress(run, progress | dict(next_action='stop', stop_reason='dispatch_unconfirmed'))
