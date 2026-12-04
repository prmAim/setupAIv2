'''Journaled draft publication. All adapter objects are installed by the operator.'''

from dataclasses import dataclass, replace
from contextlib import closing
from hashlib import sha256
import json
import os
import re
import stat
import sqlite3


from tools.cycle_recovery import canonical
from tools.draft_orbita import OrbitaProfile
from tools.project_gate import tree_id


LIMIT = 65536


@dataclass(frozen=True)
class Profile:
    repo: str
    base: str
    revision: str
    source: str
    digest: str
    image: str
    stdin: bytes
    expected: bytes
    project_tree: str = ''
    commands: tuple = ()
    protected: tuple = ()  # Reviewed, complete non-editable path/SHA-256 pairs.

    def __post_init__(self):
        for value, pattern in ((self.repo, r'[\w-]+/[\w-]+'), (self.base, r'[a-zA-Z0-9_-]+'),
                               (self.revision, '[a-f0-9]{40}'), (self.source, r'[a-z][a-z0-9_]*\.py'),
                               (self.digest, '[a-f0-9]{64}'), (self.image, 'sha256:[a-f0-9]{64}')):
            if not re.fullmatch(pattern, value, re.ASCII):
                raise ValueError('invalid operator profile')
        if any(type(v) is not bytes or len(v) > LIMIT for v in (self.stdin, self.expected)):
            raise ValueError('invalid gate vector')
        if self.commands or self.project_tree or self.protected:
            if (not re.fullmatch('[a-f0-9]{40}', self.project_tree) or not 1 <= len(self.commands) <= 4
                    or any(len(cmd) != 3 or cmd[:2] != ('-m', 'unittest') or not re.fullmatch(
                        r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+', cmd[2], re.ASCII) for cmd in self.commands)):
                raise ValueError('unsupported project test profile')
            pins = dict(self.protected)
            if (type(self.protected) is not tuple or not pins or len(pins) != len(self.protected)
                    or self.source in pins or any(not re.fullmatch('[a-f0-9]{64}', h) for h in pins.values())
                    or any(cmd[2].replace('.', '/') + '.py' not in pins for cmd in self.commands)):
                raise ValueError('missing protected project inputs')

    def snapshot(self, directory):
        # Root is operator-owned, not a user-supplied working directory.
        fd = os.open(directory / self.source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError('not a regular source')
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT or sha256(data).hexdigest() != self.digest:
            raise ValueError('unverified source')
        return data


def verify_prepared_commit(commit, head, tree, base):
    if (commit['sha'] != head or commit['tree']['sha'] != tree
            or [parent['sha'] for parent in commit['parents']] != [base]):
        raise AdapterFailure('invalid_evidence')


class AdapterFailure(Exception):
    '''Adapter-sanitized infrastructure classification; never copy arbitrary messages.'''


@dataclass
class Draft:
    profile: Profile
    directory: object
    propose: object
    gate: object
    publisher: object
    journal: object
    prepared: object = None  # Trusted engineering result: data/evidence/tree/body.

    def with_candidate(self, baseline, files, modes, engineering, *, full_run=None):
        tree = engineering['tree']
        runner = engineering['checks'][-1]['evidence']
        prepared = dict(tree=tree, body=engineering['pr_body'], evidence=runner)
        if isinstance(self.profile, OrbitaProfile):
            if full_run is not None:
                if 'full' in runner and canonical(runner['full']) != canonical(full_run):
                    raise ValueError('conflicting Orbita integration evidence')
                runner = runner | dict(full=full_run)
            data = self.profile.pack(baseline, files, modes, tree)
            # Check the actual publisher payload, including the Git modes, before any remote action.
            payload = self.publisher.orbita_tree_payload(data)
            entries = payload['tree']
            edits = self.profile.edits(data)
            if (payload['base_tree'] != self.profile.project_tree or len(entries) != len(edits)
                    or {row['path'] for row in entries} != edits.keys()
                    or any(row['type'] != 'blob' or row['mode'] != modes[row['path']] for row in entries)
                    or tree_id(baseline | {r['path']: r['content'].encode('utf-8') for r in entries}, modes) != tree):
                raise ValueError('publisher tree differs from runner')
            prepared.update(data=data, evidence=dict(tree=tree, runs=runner), paths=tuple(baseline))
            if 'candidate_reproduction' in runner:
                from tools.draft_orbita import PATHS
                from tools.orbita_profile_check import regression_extension
                if not regression_extension(baseline[PATHS[1]], files[PATHS[1]]):
                    raise ValueError('regression suite changed')
                prepared['red_tree'] = tree_id(self.profile.baseline_with_tests(baseline, files), modes)
        else:
            prepared['data'] = files[self.profile.source]
        return replace(self, prepared=prepared)

    def recovery_artifacts(self, claim):
        """Read the already journaled candidate and tested evidence for recovery."""
        with closing(sqlite3.connect(self.journal)) as db:
            candidate = db.execute('SELECT binding,data FROM candidate WHERE run=?', (claim['run_id'],)).fetchone()
            proof = db.execute('SELECT binding,digest,head,evidence FROM proof WHERE run=?', (claim['run_id'],)).fetchone()
        if (not candidate or not proof or candidate[0] != self.binding(claim)
                or proof[0] != candidate[0] or sha256(candidate[1]).hexdigest() != proof[1]):
            raise ValueError('unverified recovery artifacts')
        evidence = json.loads(proof[3])
        if isinstance(self.profile, OrbitaProfile):
            if candidate[1] != self.prepared['data'] or canonical(evidence) != canonical(self.prepared['evidence']):
                raise ValueError('Orbita candidate or evidence changed')
        edits = (self.profile.edits(candidate[1]) if isinstance(self.profile, OrbitaProfile)
                 else {self.profile.source: candidate[1]})
        return edits, evidence

    def binding(self, claim):
        identity = (self.profile, claim['repo'], claim['number'], claim['owner'], claim['claim_id'])
        if self.prepared is not None:
            identity += (sha256(self.prepared['data']).hexdigest(), self.prepared['tree'],
                         json.dumps(self.prepared['evidence'], sort_keys=True), self.prepared['body'])
        return sha256(repr(identity).encode()).hexdigest()

    def _orbita_admission(self, claim):
        """Bind the late IT receipt before any effect and restore it on restart."""
        evidence = self.prepared['evidence']
        tree, runs = self.prepared['tree'], evidence['runs']
        if evidence['tree'] != tree:
            raise ValueError('Orbita evidence tree changed')
        if 'full' not in runs:
            if self.journal.is_file():
                with closing(sqlite3.connect(self.journal)) as db:
                    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orbita_full'").fetchone()
                    row = db.execute('SELECT binding,receipt FROM orbita_full WHERE run=?',
                                     (claim['run_id'],)).fetchone() if exists else None
                if row:
                    runs = runs | dict(full=json.loads(row[1]))
                    self.prepared = self.prepared | dict(evidence=evidence | dict(runs=runs))
                    if self.binding(claim) != row[0]:
                        raise ValueError('Orbita admission changed')
        if not self.profile.publication_evidence(runs, tree, self.prepared['paths'], red_tree=self.prepared.get('red_tree')):
            return False
        binding = self.binding(claim)
        receipt = json.dumps(runs['full'], sort_keys=True)
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS orbita_full (run TEXT PRIMARY KEY, binding TEXT, receipt TEXT)')
            db.execute('INSERT OR IGNORE INTO orbita_full VALUES (?,?,?)', (claim['run_id'], binding, receipt))
            if db.execute('SELECT binding,receipt FROM orbita_full WHERE run=?',
                          (claim['run_id'],)).fetchone() != (binding, receipt):
                raise ValueError('Orbita admission changed')
        return True

    def own_ref(self, claim):
        if not self.journal.is_file():
            return None
        with closing(sqlite3.connect(self.journal)) as db:
            if not db.execute('SELECT 1 FROM sqlite_master WHERE name=?', ('proof',)).fetchone():
                return None
            row = db.execute('SELECT head FROM proof WHERE run=? AND binding=?',
                             (claim['run_id'], self.binding(claim))).fetchone()
        if row and re.fullmatch('[a-f0-9]{40}', row[0]):
            return claim['repo'], 'setupai/{number}-{run_id}'.format(**claim), row[0]

    @staticmethod
    def _single_source_evidence(p, evidence, digest, report, proof):
        fields = {'commands', 'edit_sha256', 'tree', 'baseline', 'protected', 'inspected_image',
                  'image', 'status', 'container', 'exit', 'duration_ms'}
        if not isinstance(evidence, dict) or set(evidence) != fields:
            return report
        if (evidence['image'] != p.image or evidence['inspected_image'] != p.image
                or evidence['baseline'] != p.project_tree or evidence['protected'] != dict(p.protected)
                or evidence['commands'] != list(map(list, p.commands)) or evidence['edit_sha256'] != digest
                or evidence['tree'] == p.project_tree or not re.fullmatch('[a-f0-9]{40}', evidence['tree'])):
            return report
        if (not re.fullmatch('[a-f0-9]{64}', evidence.get('container', ''))
                or type(evidence.get('exit')) is not int or type(evidence.get('duration_ms')) is not int
                or evidence['duration_ms'] < 0):
            return report
        report.update({k: evidence[k] for k in ('container', 'exit', 'duration_ms')},
                      changed=[p.source], edit_sha256=digest, gate=p.commands)
        if not proof and evidence.get('status') == 'failed':
            return report | dict(status='test_failed')
        if evidence.get('status') != 'passed' or evidence['exit'] != 0:
            return report
        return None

    def __call__(self, claim, task, recheck):
        p, remote = self.profile, self.publisher
        report = dict(**claim, base=p.revision, image=p.image, head=None, status='not_run')
        unconfirmed = False
        orbita = isinstance(p, OrbitaProfile)
        if p.repo != claim['repo'] or (not orbita and (not p.commands or not p.protected)):
            return report
        stage = 'snapshot'
        try:
            if orbita and self.prepared is None:
                return report
            if orbita:
                stage = 'evidence'
                tree = self.prepared['tree']
                report.update(changed=list(p.edits(self.prepared['data'])), tree=tree)
                if not self._orbita_admission(claim):
                    return report | dict(status='full_checks_required')
            source = None if orbita else p.snapshot(self.directory)
            report['profile_digest'] = sha256(repr(p).encode()).hexdigest()
            binding = self.binding(claim)
            stage = 'candidate'
            with closing(sqlite3.connect(self.journal)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS candidate (run TEXT PRIMARY KEY, binding TEXT, data BLOB)')
                row = db.execute('SELECT binding,data FROM candidate WHERE run=?', (claim['run_id'],)).fetchone()
                if row:
                    if row[0] != binding:
                        return report | dict(status='profile_changed')
                    data = row[1]
                elif orbita:
                    data = self.prepared['data']
                else:
                    edit = ({p.source: self.prepared['data']} if self.prepared is not None
                            else self.propose({p.source: source}, task))
                    if type(edit) is not dict or set(edit) != {p.source}:
                        return report | dict(status='invalid_edit')
                    data = edit[p.source]
                if not orbita and (type(data) is not bytes or not 0 < len(data) <= LIMIT or data == source):
                    return report | dict(status='invalid_edit')
                if not row:
                    db.execute('INSERT INTO candidate VALUES (?,?,?)', (claim['run_id'], binding, data))
            digest = sha256(data).hexdigest()
            stage = 'evidence'
            with closing(sqlite3.connect(self.journal)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS proof (run TEXT PRIMARY KEY, binding TEXT, digest TEXT, head TEXT, evidence TEXT)')
                proof = db.execute('SELECT binding,digest,head,evidence FROM proof WHERE run=?', (claim['run_id'],)).fetchone()
            if proof:
                # Only passing, well-formed evidence can have been journaled.
                report['status'] = 'invalid_evidence'
                if (proof[:2] != (binding, digest) or not re.fullmatch('[a-f0-9]{40}', proof[2])
                        or proof[2] == p.revision):
                    return report
            evidence = (json.loads(proof[3]) if proof else self.prepared['evidence']
                        if self.prepared is not None else self.gate(p, data))
            if self.prepared is not None and (evidence['tree'] != self.prepared['tree']
                    or orbita and canonical(evidence) != canonical(self.prepared['evidence'])
                    or data != self.prepared['data'] or not isinstance(self.prepared['body'], str)
                    or not self.prepared['body'].strip()):
                return report | dict(status='invalid_evidence')
            if not orbita:
                invalid = self._single_source_evidence(p, evidence, digest, report, proof)
                if invalid is not None:
                    return invalid
            report['status'] = 'not_run'
            stage = 'prepare'
            branch = 'setupai/{number}-{run_id}'.format(**claim)
            if remote.ref(p.repo, p.base) != p.revision:
                return report | dict(status='remote_conflict')
            if proof:
                head = proof[2]
            else:
                recheck()
                head = remote.prepare(claim, p, data, tested_tree=evidence['tree'])
            if not re.fullmatch('[a-f0-9]{40}', head) or head == p.revision:
                return report
            def verify_commit():
                commit = remote.commit(p.repo, head)
                verify_prepared_commit(commit, head, evidence['tree'], p.revision)
            verify_commit()
            if not proof:
                with closing(sqlite3.connect(self.journal)) as db, db:
                    db.execute('INSERT INTO proof VALUES (?,?,?,?,?)',
                               (claim['run_id'], binding, digest, head, json.dumps(evidence)))
            report.update(head=head, branch=branch)
            stage = 'publication'
            def observe():
                return remote.ref(p.repo, branch), remote.drafts(p.repo, branch)
            def attempt(kind, write, *args):
                nonlocal unconfirmed
                verify_commit()
                recheck((p.repo, branch, head) if kind == 'pr' else None)
                with closing(sqlite3.connect(self.journal)) as db, db:
                    db.execute('CREATE TABLE IF NOT EXISTS intent (run TEXT, kind TEXT, PRIMARY KEY(run,kind))')
                    if not db.execute('INSERT OR IGNORE INTO intent VALUES (?,?)', (claim['run_id'], kind)).rowcount:
                        return False
                try:
                    unconfirmed = True
                    write(*args)
                except (TimeoutError, ConnectionError):
                    pass  # Never infer success or retry here. Read the remote.
                return True
            ref, prs = observe()
            if ref is None and prs == []:
                if not attempt('ref', remote.create_ref, p.repo, branch, head):
                    return report | dict(status='write_unconfirmed')
                ref, prs = observe()
                if ref is None:
                    return report | dict(status='write_unconfirmed')
            if ref != head:
                return report | dict(status='remote_conflict')
            unconfirmed = False
            if prs == []:
                def create():
                    if self.prepared is None:
                        remote.create_draft(p.repo, branch, p.base, claim['number'])
                    else:
                        remote.create_draft(p.repo, branch, p.base, claim['number'], body=self.prepared['body'])
                if not attempt('pr', create):
                    return report | dict(status='write_unconfirmed')
            ref, prs = observe()
            if prs == []:
                return report | dict(status='write_unconfirmed')
            if ref == head and remote.ref(p.repo, p.base) == p.revision and len(prs) == 1:
                pr = prs[0]
                expected = dict(repo=p.repo, base_repo=p.repo, branch=branch, base=p.base, head=head, state='open')
                if (all(pr.get(k) == v for k, v in expected.items()) and pr.get('draft') is True
                        and (self.prepared is None or pr.get('body') == self.prepared['body'])
                        and type(pr.get('number')) is int and pr['number'] > 0):
                    with closing(sqlite3.connect(self.journal)) as db, db:
                        db.execute('CREATE TABLE IF NOT EXISTS published (run TEXT PRIMARY KEY, number INTEGER)')
                        db.execute('INSERT OR IGNORE INTO published VALUES (?,?)', (claim['run_id'], pr['number']))
                        confirmed, = db.execute('SELECT number FROM published WHERE run=?', (claim['run_id'],)).fetchone()
                        if confirmed != pr['number']:
                            return report | dict(status='remote_conflict')
                    return report | dict(status='draft', pr='https://github.com/{}/pull/{}'.format(p.repo, pr['number']))
            return report | dict(status='remote_conflict')
        except AdapterFailure as exc:
            report['status'] = 'adapter_error'
            if exc.args in [('quota_exhausted',), ('auth_expired',), ('network_blocked',), ('invalid_evidence',)]:
                report['status'] = exc.args[0]
        except (ConnectionError, TimeoutError):
            report['status'] = 'network_blocked'
        except sqlite3.Error:
            report['status'] = 'journal_error'
        except OSError:
            report['status'] = 'io_error'
        except (ValueError, KeyError, TypeError):
            report['status'] = 'validation_failed'
        if unconfirmed:
            report['status'] = 'write_unconfirmed'
        report['failure_stage'] = stage
        return report
