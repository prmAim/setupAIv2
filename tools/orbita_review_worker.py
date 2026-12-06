"""One detached review of the sealed Orbita #65 input. The input never grants permission."""
from contextlib import closing, contextmanager
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
import time

from tools.cycle_recovery import fingerprint
from tools.select_issue import Diagnostic, unique_object

REVIEW_LEDGER_DIR = 'review-ledger-65-c20cb72-contract'
INPUT_DIGEST = '0da2d5158e18b4bb3b58628e5a9a21cbd4a2a4d63205304e90a6b974d09007c2'
CONTEXT_DIGEST = '803c69082a5a67228baa523be6a2dba87f4f49d1e2b120fda33bfcd28b2d0969'
GRANT = Path('/review-grant/approval.json')


def read_object(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('invalid review input')
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def validated_grant(path, *, revision=None, now=None):
    try:
        grant = read_object(path)
        start, expires = grant['start'], grant['expires']
        now = time.time() if now is None else now
        revision = os.environ.get('SETUPAIV2_REVIEW_REVISION', '') if revision is None else revision
        if (re.fullmatch('[0-9a-f]{40}', revision) and type(start) is int and type(expires) is int and expires == start + 3600
                and start <= now < expires and grant['authorized'] is True
                and grant == dict(authorized=True, packet=INPUT_DIGEST, action='review-published',
                                  start=start, expires=expires, worker_commit=revision)):
            return grant
    except (OSError, TypeError, KeyError, ValueError, Diagnostic, RecursionError):
        pass
    raise PermissionError('orbita_model_permission_missing')


def read_grant(path, *, revision=None, now=None):
    return fingerprint(validated_grant(path, revision=revision, now=now))


def valid_invocation(role, skill, context, tools):
    return (role == 'review-published' and skill == 'code-review' and not tools
            and fingerprint(context) == CONTEXT_DIGEST)


def load_input(root):
    names = {'snapshot.json', 'approval.json', 'context.json', 'history.json', 'runner.json'}
    if root.is_symlink() or {p.name for p in root.iterdir()} != names:
        raise ValueError('review_package_changed')
    spec = read_object(root/'snapshot.json')
    ctx = read_object(root/'context.json')
    if (fingerprint(spec) != INPUT_DIGEST or spec['context_digest'] != CONTEXT_DIGEST
            or not valid_invocation('review-published','code-review',ctx,[])
            or fingerprint(read_object(root/'history.json')) != spec['history_digest']
            or fingerprint(read_object(root/'runner.json')) != spec['runner_digest']
            or fingerprint(read_object(root/'approval.json')) != fingerprint(
                dict(authorized=False, run=spec['run'], packet=INPUT_DIGEST))):
        raise ValueError('review_package_changed')
    return spec, ctx


def review_user(root, state):
    """Run as the WSL operator who owns the private packet and review ledger."""
    try:
        uid, gid = os.geteuid(), os.getegid()
        state_info = state.stat()
        owners = root.stat().st_uid, state_info.st_uid
    except (AttributeError, OSError):
        raise ValueError('review_owner_unconfirmed') from None
    if uid <= 0 or gid <= 0 or owners != (uid, uid):
        raise ValueError('review_owner_unconfirmed')
    if state_info.st_mode & 0o077:
        raise ValueError('review_ledger_not_private')
    return f'{uid}:{gid}'


@contextmanager
def container_args(root, grant_dir, state, revision, *, claim_state, readback=False):
    """Arguments for docker run. Keep the pinned archive alive until the worker exits."""
    from tools.orbita_operator_launch import WORKER_PYTHON, WORKER_LIMITS, archived_worker_source, bind
    from tools.orbita_operator_recovery import check_journal

    user = review_user(root, state)
    spec, _ = load_input(root)
    run_dir = Path.home()/'setupai-orbita64'/spec['run']
    directories = [root, state, claim_state]
    if not readback and grant_dir is not None:
        directories.append(grant_dir)
    if (not re.fullmatch('[0-9a-f]{40}', revision)
            or claim_state != run_dir/'state' or state != run_dir/REVIEW_LEDGER_DIR
            or readback != (grant_dir is None)
            or any(p != p.resolve(strict=True) or not p.is_dir() for p in directories)
            or any(a.is_relative_to(b) for i,a in enumerate(directories)
                   for j,b in enumerate(directories) if i != j)
            or (not readback and {p.name for p in grant_dir.iterdir()} != {'approval.json'})
            or any(p.name not in {'exact-review.sqlite', 'exact-review.sqlite-wal', 'exact-review.sqlite-shm',
                                  'exact-review.sqlite-journal'} or p.is_symlink() or not p.is_file()
                   or p.stat().st_nlink != 1 for p in state.iterdir())):
        raise ValueError('invalid review mounts')
    check_journal(claim_state,35400207,spec['run'])
    with archived_worker_source(revision) as source:
        grant_mount = [] if readback else ['--mount',bind(grant_dir,'/review-grant')]
        yield ['--rm',*WORKER_LIMITS,'--user='+user,'--network=none','--env=SETUPAIV2_REVIEW_REVISION='+revision,
               '--mount',bind(source/'tools','/probe/tools'),'--mount',bind(source/'infra/deerflow/engineering-skills','/bundle'),
               '--mount',bind(root,'/review-input'),*grant_mount,'--mount',bind(state,'/state',not readback),
               '--entrypoint',WORKER_PYTHON,spec['runtime_image'],'-B','-m','tools.orbita_review_worker',*(['--readback'] if readback else [])]


def run_review(root, grant_path, state, bundle):
    from tools.cycle_recovery import Recovery
    from tools.deerflow_skills import bundle_digest
    from tools.orbita_pr_gate import review_exact_head

    spec, ctx = load_input(root)
    if bundle_digest(bundle) != spec['skills_bundle']:
        raise ValueError('skill_admission_revoked')
    grant_digest = read_grant(grant_path)
    # The host mounts only this packet's review ledger writable. The old claim,
    # execution database and GitHub credentials are not given to the role.
    try:
        recovery = Recovery(state/'exact-review.sqlite')
    except sqlite3.Error:
        raise PayloadLedgerUnavailable from None
    def load_role():
        from tools.orbita_review_provider import ScopedReviewRole
        return ScopedReviewRole(bundle, grant_path, grant_digest)
    def authorize(phase):
        from tools.orbita_review_provider import review_credential
        grant = validated_grant(grant_path)
        if phase != 'review' or fingerprint(grant) != grant_digest:
            return False
        review_credential(grant['expires'])
        return True

    return review_exact_head(ctx, recovery, spec['run'], authorize, load_role)


class PayloadLedgerUnavailable(Exception):
    """The worker could not open its dedicated ledger before role execution."""


def readback(root, state):
    """Report persisted evidence without reopening the grant or writing the ledger."""
    spec, ctx = load_input(root)
    path = state/'exact-review.sqlite'
    if path.is_symlink() or not path.is_file():
        raise ValueError('review_receipt_unavailable')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
        row = db.execute('SELECT payload FROM progress WHERE run=?', (spec['run']+':published-review',)).fetchone()
    receipt = json.loads(row[0], object_pairs_hook=unique_object) if row else {}
    if receipt.get('binding') != fingerprint(ctx) or receipt.get('head') != ctx['head']:
        raise ValueError('review_receipt_changed')
    return dict(status='recorded', authorized=False, receipt=receipt)


def main():
    from tools.orbita_pilot_worker import PilotStop
    try:
        if sys.argv[1:] == ['--readback']:
            receipt = readback(Path('/review-input'), Path('/state'))
        elif not sys.argv[1:]:
            receipt = run_review(Path('/review-input'), GRANT, Path('/state'), Path('/bundle'))
        else:
            raise ValueError('invalid worker action')
    except PayloadLedgerUnavailable:
        print(json.dumps(dict(status='stopped', reason='review_ledger_open_failed')))
        return 1
    except sqlite3.Error:
        print(json.dumps(dict(status='stopped', reason='review_ledger_unconfirmed')))
        return 1
    except (ValueError, OSError, KeyError, TypeError, Diagnostic, PilotStop) as exc:
        reason = str(exc) if isinstance(exc, PilotStop) else 'review_input_or_permission_unconfirmed'
        print(json.dumps(dict(status='stopped', reason=reason)))
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
