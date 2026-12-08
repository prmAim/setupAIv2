'''Single-host claim boundary. Adapters and state directory are operator-owned.'''

from contextlib import contextmanager
from dataclasses import dataclass
import json
import http.client
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .cycle_recovery import fingerprint
from .select_issue import Diagnostic, eligible, ineligibility, gh, pages, pinned_profile, select, unique_object, validate_profile


@contextmanager
def locked(state):
    import fcntl  # The writer is supported only on a local Linux host.
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try:
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Diagnostic('repository lock wait expired') from None
                time.sleep(0.05)
        yield fd
    finally:
        os.close(fd)


def verify(issue_read, body, owner, known_id):
    comment_id = None
    def proof(markers):
        nonlocal comment_id
        if len(markers) != 1:
            return False
        marker = markers[0]
        comment_id = marker['id']
        return (type(comment_id) is int and comment_id > 0 and known_id in (None, comment_id)
                and marker['body'] == body and marker['user']['type'] == 'User'
                and type(marker['user']['id']) is int and marker['user']['id'] == owner
                and isinstance(marker['created_at'], str) and bool(marker['created_at'])
                and marker['updated_at'] == marker['created_at'])
    if not issue_read(verify_claim=proof):
        raise Diagnostic('remote claim ownership or eligibility not confirmed')
    return comment_id


class UnstableDiscussion(Diagnostic):
    pass


def stable_comments(issue, read_pages, read_issue):
    rows = read_pages()
    ids = [row['id'] for row in rows]
    if (type(issue['comments']) is not int or len(ids) != issue['comments']
            or any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids)
            or rows != read_pages() or issue != read_issue()):
        raise UnstableDiscussion('incomplete or unstable comment evidence')
    return rows


def _stable_comments(github, get_issue, issue, path):
    return stable_comments(issue, lambda: pages(github, path), lambda: github(get_issue))


def _claim_intents(state):
    intents, numbers = {}, set()
    for path in state.iterdir():
        match = re.fullmatch(r'([1-9][0-9]*)\.([a-f0-9]{32})\.([1-9][0-9]*)(?:\.([1-9][0-9]*))?', path.name)
        if not match or match[2] in intents or int(match[1]) in numbers:
            raise Diagnostic('invalid claim journal')
        numbers.add(int(match[1]))
        intents[match[2]] = (int(match[1]), int(match[3]), int(match[4]) if match[4] else None)
    return intents, numbers


def claim_record_path(state, number, run, owner, comment_id=None):
    """Canonical path for an intent or a confirmed local claim receipt."""
    name = f'{number}.{run}.{owner}'
    return Path(state) / (name if comment_id is None else f'{name}.{comment_id}')


def resume_or_claim(name, run_id, *, expected_number=None, packet_issue=None, **options):
    """Resume only a durable intent; a failed read before intent may select again.

    Caller holds a separate execution lock. A concurrent writer between this
    read and run_profile is still rejected by run_profile's journal check.
    """
    if packet_issue is not None and packet_issue.number != expected_number:
        raise Diagnostic('packet_issue_identity_changed')
    with locked(options['state']):
        intents, _ = _claim_intents(options['state'])
        resume = run_id in intents
        if expected_number is not None and resume and intents[run_id][0] != expected_number:
            raise Diagnostic('claim task changed')
    if expected_number is not None and not resume and packet_issue is None:
        selected = select([name], {name: options['profile']}, options['github'])
        if selected.get('status') != 'selected' or selected.get('number') != expected_number:
            return dict(status='diagnostic', phase='prewrite', reason='next_task_changed')
    return run_profile(name, run_id, resume=resume, include_receipt=True, packet_issue=packet_issue, **options)


class ForeignComment(Diagnostic):
    def __init__(self, comment_id):
        super().__init__('foreign_issue_comment')
        self.comment_id = comment_id


def check_discussion(rows, owner, claim_id):
    after_claim = False
    for row in rows:
        if after_claim:
            actor = row.get('user')
            actor_id = actor.get('id') if isinstance(actor, dict) else None
            if type(actor_id) is not int or actor_id <= 0:
                raise Diagnostic('unknown comment author')
            if actor_id != owner:
                raise ForeignComment(row['id'])
        after_claim |= row['id'] == claim_id


def verify_owned_claim(claim, github):
    """Read-only lifecycle proof under the caller's execution lock.

    Initial eligibility remains in run_profile. This proves the original marker,
    not permission to write, merge or close. Policy is checked separately.
    """
    repo, number, run, owner, known = (claim[k] for k in
                                      ('repo', 'number', 'run_id', 'owner', 'claim_id'))
    from .select_issue import REPOSITORY
    if (not isinstance(repo, str) or not REPOSITORY.fullmatch(repo)
            or type(number) is not int or number <= 0 or type(owner) is not int or owner <= 0
            or type(known) is not int or known <= 0 or not isinstance(run, str)
            or not re.fullmatch('[0-9a-f]{32}', run)):
        raise Diagnostic('invalid owned claim identity')
    path = f'repos/{repo}/issues/{number}'

    def read(*, verify_claim):
        issue = github(['--method', 'GET', path])
        if (type(issue['number']) is not int or issue['number'] != number or 'pull_request' in issue
                or issue['repository_url'].lower() != f'https://api.github.com/repos/{repo}'.lower()
                or issue['state'] not in ('open', 'closed')):
            raise Diagnostic('incomplete or unstable ownership evidence')
        rows = _stable_comments(github, ['--method', 'GET', path], issue, path + '/comments?per_page=100')
        # The confirmed claim is the durable boundary in chronological issue comments.
        check_discussion(rows, owner, known)
        return verify_claim([row for row in rows if '<!-- setupai:claim' in row['body'].lower()])

    return verify(read, f'<!-- setupai:claim v1 {repo}#{number} {run} {owner} -->', owner, known)


class PacketIssueRejected(Diagnostic):
    pass


@dataclass(frozen=True)
class PacketIssue:
    number: int
    node_id: str
    body_digest: str

    def read(self, github, profile, owner, *, verify_claim=None):
        number = self.number
        repo = profile['repo']
        path = f'repos/{repo}/issues/{number}'
        request = ['--method', 'GET', path]
        issue = github(request)
        if (type(number) is not int or number <= 0 or issue['number'] != number
                or not self.node_id or issue['node_id'] != self.node_id):
            raise PacketIssueRejected('packet_issue_identity_changed')
        if fingerprint(issue['body']) != self.body_digest:
            raise PacketIssueRejected('packet_issue_body_changed')
        rows = _stable_comments(github, request, issue, path + '/comments?per_page=100')
        for row in rows:
            if row['user']['id'] != owner:
                raise ForeignComment(row['id'])
        reason = ineligibility(github, repo, issue, profile['trusted_user_ids'],
                               read_comments=lambda *_: rows, verify_claim=verify_claim)
        if reason:
            raise PacketIssueRejected(reason)
        if github(request) != issue:
            raise PacketIssueRejected('packet_issue_changed')
        return True


def select_for_claim(name, profile, github):
    observed = {}
    def remember(adapter, path):
        observed[path] = pages(adapter, path)
        return observed[path]

    def changed(before, after):
        if len(before) == len(after):
            changes = [(a, b) for a, b in zip(before, after) if a != b]
            if len(changes) == 1:
                a, b = changes[0]
                delta = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
                path = 'repos/{}/issues/{}/comments?per_page=100'.format(profile['repo'], a['number'])
                if (delta <= {'comments', 'updated_at'} and type(a['comments']) is int
                        and type(b['comments']) is int and b['comments'] == a['comments'] + 1
                        and path in observed and len(observed[path]) in (a['comments'], b['comments'])):
                    return dict(status='check_race', number=a['number'], after=b, observed=observed[path])
        raise Diagnostic('queue changed during selection')

    return select([name], {name: profile}, github, read_comments=remember, on_change=changed)


def run_profile(name, run_id, *, resume, profile, github, post, approved_repo, owner, state,
                include_receipt=False, packet_issue=None):
    phase = 'verification' if resume else 'prewrite'
    try:
        if (profile['repo'] != approved_repo or type(owner) is not int or owner <= 0
                or not re.fullmatch('[0-9a-f]{32}', run_id)):
            raise Diagnostic('invalid claim approval or run identity')
        validate_profile(profile)
        selected = None if resume or packet_issue is not None else select_for_claim(name, profile, github)
        with locked(state) as directory:
            # The filename is the entire immutable write-ahead intent. No torn JSON.
            intents, numbers = _claim_intents(state)
            known_id = None
            if resume:
                if run_id not in intents or intents[run_id][1] != owner:
                    raise Diagnostic('no matching claim intent')
                number, _, known_id = intents[run_id]
            else:
                if run_id in intents:
                    raise Diagnostic('run already has intent; use resume')
                if selected and selected['status'] == 'no_work':
                    return selected
                number = packet_issue.number if packet_issue is not None else selected['number']

            def issue_read(**kwargs):
                if packet_issue is not None:
                    if number != packet_issue.number:
                        raise Diagnostic('claim task changed')
                    return packet_issue.read(github, profile, owner, **kwargs)
                get_issue = ['--method', 'GET', f'repos/{approved_repo}/issues/{number}']
                issue = github(get_issue)
                if type(issue['number']) is not int or issue['number'] != number:
                    raise Diagnostic('issue identity changed')
                discussion_checked = False
                def stable_comments(adapter, path):
                    nonlocal discussion_checked
                    rows = _stable_comments(adapter, get_issue, issue, path)
                    if include_receipt and 'verify_claim' in kwargs:
                        matches = [r['id'] for r in rows if r.get('body') == marker(run_id, owner)
                                   and r.get('user', {}).get('id') == owner]
                        if known_id or len(matches) == 1:
                            check_discussion(rows, owner, known_id or matches[0])
                        discussion_checked = True
                    if selected and selected['status'] == 'check_race':
                        after = selected['after']
                        if (any(issue.get(k) != v for k, v in after.items()) or not rows
                                or rows[-1]['id'] != winner_id or selected['observed'] not in (rows, rows[:-1])):
                            raise Diagnostic('unexplained change during selection')
                    return rows
                admitted = eligible(github, approved_repo, issue, profile['trusted_user_ids'],
                                    read_comments=stable_comments, **kwargs)
                if include_receipt and 'verify_claim' in kwargs and not discussion_checked:
                    # Eligibility can return on changed labels or state before reading any comments.
                    stable_comments(github, get_issue[-1] + '/comments?per_page=100')
                return admitted

            def marker(run, actor):
                return f'<!-- setupai:claim v1 {approved_repo}#{number} {run} {actor} -->'

            if selected and selected['status'] == 'check_race':
                for run, (n, actor, winner_id) in intents.items():
                    if n == number and winner_id is not None:
                        verify(issue_read, marker(run, actor), actor, winner_id)
                        return dict(status='lost_race')
                raise Diagnostic('queue change without a confirmed competing claim')
            body = marker(run_id, owner)
            record = claim_record_path(state, number, run_id, owner)
            if not resume:
                if not issue_read():
                    return dict(status='lost_race')
                if number in numbers:
                    raise Diagnostic('unresolved earlier claim intent')
                with record.open('xb') as intent:
                    os.fsync(intent.fileno())
                os.fsync(directory)
                phase = 'write_unconfirmed'
                known_id = post(approved_repo, number, body)['id']
                if type(known_id) is not int or known_id <= 0:
                    raise Diagnostic('invalid comment ID in POST response')
                record.rename(claim_record_path(state, number, run_id, owner, known_id))
                os.fsync(directory)
            comment_id = verify(issue_read, body, owner, known_id)
            if known_id is None:
                record.rename(claim_record_path(state, number, run_id, owner, comment_id))
                os.fsync(directory)
        result = dict(status='verified_only' if resume else 'claimed', repo=approved_repo, number=number,
                      run_id=run_id, owner=owner)
        return result | (dict(claim_id=comment_id) if include_receipt else {})
    except PacketIssueRejected as error:
        return dict(status='packet_issue_rejected', phase=phase, reason=str(error))
    except ForeignComment as error:
        return dict(status='foreign_comment', repo=approved_repo, number=number,
                    comment_id=error.comment_id)
    except Diagnostic as error:
        return dict(status='diagnostic', phase=phase, reason=str(error))
    except (ImportError, OSError, ValueError, AttributeError, TypeError, KeyError,
            subprocess.SubprocessError, http.client.HTTPException):
        return dict(status='diagnostic', phase=phase, reason='unreadable local or remote claim state')


def command(argv):
    try:
        if (sys.platform != 'linux' or len(argv) not in (2, 3)
                or not re.fullmatch('[a-zA-Z0-9_-]+', argv[0])
                or not re.fullmatch('[a-f0-9]{32}', argv[1]) or argv[2:] not in ([], ['--resume'])):
            raise Diagnostic('expected PROFILE RUN_ID [--resume] on Linux')
        name, run = argv[:2]
        root = Path('/etc/setupAIv2')
        grants = json.loads((root / 'claim-profiles.json').read_text(), object_pairs_hook=unique_object)
        grant = grants[name]
        if set(grant) != {'repo', 'revision', 'owner'} or type(grant['owner']) is not int or grant['owner'] <= 0:
            raise Diagnostic('invalid claim approval')
        repo, owner = grant['repo'], grant['owner']
        profile = pinned_profile(name, gh, required_pin=dict(repo=repo, revision=grant['revision']))
        validate_profile(profile)
        token = (root / 'claim-credentials' / repo.lower()).read_text().strip()
        if not re.fullmatch('github_pat_[A-Za-z0-9_]+', token):
            raise Diagnostic('invalid claim credential')

        def request(method, path, data=None):
            # Fixed origin, no redirects, retries, shared gh config or stderr with secrets.
            conn = http.client.HTTPSConnection('api.github.com', timeout=60)
            try:
                conn.request(method, path, data, {'Authorization': 'Bearer ' + token,
                             'User-Agent': 'setupAIv2-claim', 'Content-Type': 'application/json'})
                reply = conn.getresponse()
                if reply.status != (200 if method == 'GET' else 201):
                    raise Diagnostic('unconfirmed claim adapter response')
                return json.load(reply, object_pairs_hook=unique_object)
            finally:
                conn.close()

        actor = request('GET', '/user')
        if actor['type'] != 'User' or type(actor['id']) is not int or actor['id'] != owner:
            raise Diagnostic('claim credential owner mismatch')

        def post(repository, number, body):
            return request('POST', f'/repos/{repository}/issues/{number}/comments', json.dumps(dict(body=body)))

        return run_profile(name, run, resume=bool(argv[2:]), profile=profile, github=gh, post=post,
                           approved_repo=repo, owner=owner, state=Path('/var/lib/setupAIv2/claims') / repo.lower())
    except Diagnostic as error:
        return dict(status='diagnostic', phase='prewrite', reason=str(error))
    except (OSError, ValueError, TypeError, AttributeError, KeyError, http.client.HTTPException):
        return dict(status='diagnostic', phase='prewrite', reason='unconfirmed claim configuration or remote state')


if __name__ == '__main__':
    result = command(sys.argv[1:])
    print(json.dumps(result))
    sys.exit(2 if result['status'] == 'diagnostic' else 0)
