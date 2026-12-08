"""Durable, project-bound work packages. Progress never grants live permission.

The controller owns this database; candidate code must not mount it. SQLite
transactions serialize writers, including next-task assignment after a crash.
"""
from contextlib import closing
from hashlib import sha256
import base64
import json
import math
from pathlib import Path, PurePosixPath
import re
import sqlite3
import time

from tools.cycle_ci import CIObservationError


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

    def initial_progress(self, run, initial):
        """Start a durable interval once, even when supervisors start concurrently."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT OR IGNORE INTO progress VALUES (?,?)', (run, canonical(initial)))
            return json.loads(db.execute('SELECT payload FROM progress WHERE run=?', (run,)).fetchone()[0])

    def progress(self, run, update=None, *, terminal_status=None):
        """Optionally preserve a terminal status atomically against concurrent writers."""
        with closing(sqlite3.connect(self.path)) as db, db:
            if update is not None:
                if terminal_status is not None:
                    db.execute('BEGIN IMMEDIATE')
                    old = db.execute('SELECT payload FROM progress WHERE run=?', (run,)).fetchone()
                    if old is not None and json.loads(old[0]).get('status') == terminal_status:
                        return json.loads(old[0])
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

    def effect_reserved(self, operation, binding):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT 1 FROM effect WHERE operation=? AND binding=?',
                              (operation, binding)).fetchone() is not None

    def reserve_effect(self, operation, binding, *, initial=None):
        """Commit intent before I/O; an uncertain intent is never automatically retried."""
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute('SELECT binding FROM effect WHERE operation=?', (operation,)).fetchone()
            if row:
                if row[0] != binding:
                    raise ValueError('effect binding changed')
                return False
            reserved = db.execute('INSERT OR IGNORE INTO effect VALUES (?,?)', (operation, binding)).rowcount
            if reserved and initial is not None:
                db.execute('INSERT INTO progress VALUES (?,?)', (operation, canonical(initial)))
            return bool(reserved)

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

    def handoff(self, run):
        """Read a durable selection, distinguishing no selection from no work."""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT next FROM handoff WHERE run=?', (run,)).fetchone()
        return dict(task=json.loads(row[0])) if row else None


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
            receipt = dict(expected=expected, merge_commit=observation['merge_commit'])
            previous = recovery.progress(operation)
            if previous is not None and previous != receipt:
                return 'binding_changed'
            recovery.progress(operation, receipt)
            return 'merged'
        return None
    try:
        status = observe()
    except (ConnectionError, TimeoutError):
        return 'merge_unconfirmed'
    if status:
        return status
    if recovery.effect_reserved(operation, fingerprint(expected)):
        return 'merge_unconfirmed'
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


def finish_cycle(recovery, run, expected, remote, recheck, candidates, *, budget,
                 ci=None, now=None, timeout=1800, closeout=None, next_work=None, no_changes=False):
    """Offline completion controller; all remote and policy capabilities injected."""
    previous = recovery.progress(run) or {}
    if budget <= 0:
        return recovery.progress(run, previous | dict(next_action='stop', stop_reason='budget_exhausted'))
    now = time.time() if now is None else now
    if ci is not None and (type(now) not in (int, float) or not math.isfinite(now)
                          or type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0
                          or not math.isfinite(now + timeout)):
        return recovery.progress(run, previous | dict(next_action='stop', stop_reason='invalid_ci_deadline'))
    if previous.get('stop_reason') == 'ci_deadline_exceeded':
        return previous
    binding = dict(expected=expected, ci=ci.binding if ci else None)
    if no_changes:
        binding['outcome'] = 'no_changes'
    if previous.get('binding', binding) != binding:
        return recovery.progress(run, previous | dict(next_action='stop', stop_reason='binding_changed'))
    if no_changes:
        progress = previous | dict(binding=binding, next_action='stop', stop_reason=None,
                                   outcome='no_changes', verified_main=expected['head'])
        if 'pr' in expected or not recheck(expected):
            return recovery.progress(run, progress | dict(stop_reason='main_verification_failed'))
    else:
        status = reconcile_merge(recovery, run + ':merge', expected, remote, recheck)
        progress = previous | dict(binding=binding, next_action='stop',
                                   stop_reason=None if status == 'merged' else status, merge=status)
        recovery.progress(run, progress)
        if status != 'merged':
            return recovery.progress(run)
        progress['merge_commit'] = recovery.progress(run + ':merge')['merge_commit']
        progress['outcome'] = 'merged'
    if ci is None:
        return recovery.progress(run, progress | dict(stop_reason='main_ci_required'))
    if ci.repository != expected['repository']:
        return recovery.progress(run, progress | dict(stop_reason='ci_repository_changed'))
    progress.setdefault('ci_deadline', now + timeout)
    recovery.progress(run, progress)
    if now >= progress['ci_deadline'] and previous.get('main_ci', {}).get('status') != 'success':
        return recovery.progress(run, progress | dict(stop_reason='ci_deadline_exceeded'))
    try:
        observation = ci.observe(completion_sha(progress), expected['base'])
    except (ValueError, ConnectionError, TimeoutError) as error:
        reason = str(error) if isinstance(error, CIObservationError) else 'ci_observation_failed'
        return recovery.progress(run, progress | dict(stop_reason=reason))
    old_runs = {r['workflow_id']: r for r in previous.get('main_ci', {}).get('runs', [])}
    for row in observation['runs']:
        old = old_runs.get(row['workflow_id'])
        if old and (old['id'] != row['id'] or old['run_attempt'] > row['run_attempt']):
            return recovery.progress(run, progress | dict(stop_reason='ci_attempt_regressed'))
    progress['main_ci'] = observation
    if observation['status'] == 'success':
        progress.update(next_action='reconcile_criteria', stop_reason=None)
    elif observation['status'] == 'waiting' and now < progress['ci_deadline']:
        progress.update(next_action='wait_main_ci', stop_reason=None)
    else:
        progress.update(next_action='stop', stop_reason=observation['reason'] or 'ci_deadline_exceeded')
    recovery.progress(run, progress)
    if progress['next_action'] == 'reconcile_criteria' and closeout is not None:
        progress = closeout.finish(recovery, run, progress)
        if progress['next_action'] == 'closeout_confirmed' and next_work is not None:
            return next_work.finish(recovery, run, progress)
    return progress


def completion_sha(progress):
    """Keep verified main distinct from a newly observed merge commit."""
    return progress['verified_main'] if progress.get('outcome') == 'no_changes' else progress['merge_commit']


def result_review_ready(receipt, review):
    """Shared admission and recovery contract for an independent result review."""
    return (isinstance(review, dict) and review.get('binding') == fingerprint(receipt)
            and review.get('approved') is True and review.get('independent') is True
            and isinstance(review.get('reviewer'), str) and bool(review['reviewer'].strip())
            and isinstance(review.get('findings'), list))


def unchanged_result_ready(progress):
    """Validate the saved independent review and per-criterion result at main."""
    expected = progress['binding']['expected']
    receipt = progress['result_verification']['receipt']
    review = progress['result_verification']['review']
    bound = receipt['binding']
    proof = receipt['evidence']
    return (result_review_ready(receipt, review)
            and bound['repository'] == expected['repository'] and bound['issue'] == expected['issue_number']
            and bound['head'] == expected['head'] and bound['tree'] == expected['tree']
            and bound['main_sha'] == completion_sha(progress) and 'merge_sha' not in bound
            and progress['closeout']['complete'] is True
            and bool(proof) and set(proof) == set(progress['closeout']['prepared']['checked'])
            and all(row['met'] is True and row['sha'] == completion_sha(progress) for row in proof.values()))


def completion_ready(progress):
    """Check durable evidence consistency; never grants live permission."""
    try:
        expected = progress['binding']['expected']
        closeout = progress['closeout']
        readback = closeout['readback']
        required = {'criteria', 'comment'} | ({'close'} if closeout['complete'] else set())
        if closeout.get('format') == 'comment-report-v1':
            required.remove('criteria')
        unchanged = progress.get('outcome') == 'no_changes'
        outcome_ready = (progress['binding'].get('outcome') == 'no_changes'
                         and not progress.get('stop_reason') and progress.get('next_action') != 'stop'
                         and 'pr' not in expected and 'merge_commit' not in progress
                         and completion_sha(progress) == expected['head']) if unchanged else progress['merge'] == 'merged'
        if unchanged:
            runs = progress['main_ci']['runs']
            required_ci = progress['binding']['ci']['workflows']
            outcome_ready = (outcome_ready and unchanged_result_ready(progress) and len(runs) == len(required_ci)
                and {str(r['workflow_id']): r['path'] for r in runs} == required_ci)
        return (outcome_ready and progress['main_ci']['status'] == 'success'
                and bool(progress['main_ci']['runs'])
                and all(r['head_sha'] == completion_sha(progress) and r['event'] == 'push'
                        and r['head_branch'] == expected['base'] and r['status'] == 'completed'
                        and r['conclusion'] == 'success' for r in progress['main_ci']['runs'])
                and required <= closeout['receipts'].keys()
                and readback['repository'] == expected['repository']
                and readback['issue_number'] == expected['issue_number']
                and readback['main_sha'] == completion_sha(progress)
                and readback['state'] == ('closed' if closeout['complete'] else 'open')
                and (not closeout['complete'] or readback['state_reason'] == 'completed'))
    except (KeyError, TypeError, AttributeError):
        return False


def dispatch_next(recovery, run, receiver, *, recheck=None):
    """Reconcile delivery before sending. Receiver must durably deduplicate key.

    A lost receipt never triggers another send; a query resolves it or stops.
    """
    progress = recovery.progress(run)
    if not progress or progress.get('next_action') not in ('dispatch', 'dispatched'):
        return progress
    if not completion_ready(progress):
        return recovery.progress(run, progress | dict(next_action='stop', stop_reason='completion_unconfirmed'))
    if recheck is None or not recheck():
        return recovery.progress(run, progress | dict(next_action='stop', stop_reason='dispatch_not_authorized'))
    task = progress['task']
    assignment = recovery.handoff(run)
    expected = progress['binding']['expected']
    if (assignment is None or assignment['task'] != task
            or task.get('repository') != expected['repository']
            or type(task.get('issue_number')) is not int or task['issue_number'] <= 0
            or task['issue_number'] == expected['issue_number']
            or not isinstance(task.get('run_id'), str) or not re.fullmatch('[0-9a-f]{32}', task['run_id'])):
        return recovery.progress(run, progress | dict(next_action='stop', stop_reason='assignment_unconfirmed'))
    operation = run + ':dispatch'
    binding = fingerprint(task)
    try:
        receipt = receiver.observe(operation)
        if not recheck():
            return recovery.progress(run, progress | dict(next_action='stop', stop_reason='dispatch_not_authorized'))
        if receipt is None and recovery.reserve_effect(operation, binding):
            try:
                receiver.deliver(operation, task)
            except (ConnectionError, TimeoutError):
                pass
            receipt = receiver.observe(operation)
    except (ConnectionError, TimeoutError):
        receipt = None
    if receipt == binding:
        if not recheck():
            return recovery.progress(run, progress | dict(next_action='stop', stop_reason='dispatch_not_authorized'))
        return recovery.progress(run, progress | dict(next_action='dispatched', stop_reason=None))
    return recovery.progress(run, progress | dict(next_action='stop', stop_reason='dispatch_unconfirmed'))
