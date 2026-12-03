"""Explicit GitHub HTTPS composition for the issue_remote_for_claim hook.

Construction is inert. Only the operator supplies the credential and the
approved Issue snapshot. The transport sends each adapter request once.
"""
import http.client
import json
import re

from tools.cycle_closeout_github import GitHubIssueCloseout
from tools.cycle_recovery import fingerprint
from tools.select_issue import Diagnostic, REPOSITORY, unique_object


class _ResponseError(ConnectionError):
    """Safe observation failure without remote response text."""


def _request(token, method, path, payload=None):
    headers = {'Authorization': 'Bearer ' + token, 'User-Agent': 'setupAIv2-closeout',
               'Accept': 'application/vnd.github+json'}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    connection = http.client.HTTPSConnection('api.github.com', timeout=60)
    try:
        connection.request(method, '/' + path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status == 429 or (response.status == 403 and (
                response.getheader('X-RateLimit-Remaining') == '0' or response.getheader('Retry-After') is not None)):
            raise _ResponseError('closeout rate limited')
        if response.status in (401, 403):
            raise PermissionError('closeout access denied')
        if response.status != (201 if method == 'POST' and path != 'graphql' else 200):
            raise _ResponseError('unconfirmed closeout response')
        # One page can contain 100 large comments. Reject oversized responses.
        limit = 32 * 1024 * 1024
        lengths = response.headers.get_all('Content-Length', [])
        encodings = response.headers.get_all('Transfer-Encoding', [])
        declared = response.length
        if lengths and (len(lengths) != 1 or not re.fullmatch('[0-9]+', lengths[0])
                        or encodings or declared is None or declared > limit):
            raise _ResponseError('invalid closeout response length')
        if encodings and (len(encodings) != 1 or not response.chunked):
            raise _ResponseError('invalid closeout transfer encoding')
        data = response.read(limit + 1)
        if len(data) > limit or (declared is not None and len(data) != declared):
            raise _ResponseError('invalid closeout response length')
        return json.loads(data, object_pairs_hook=unique_object)
    except (PermissionError, _ResponseError):
        raise
    except (OSError, http.client.HTTPException, ValueError, RecursionError, Diagnostic):
        raise ConnectionError('unconfirmed closeout response') from None
    finally:
        connection.close()


def verify_token_owner(token, owner, *, transport=None):
    actor = transport('GET', 'user') if transport else _request(token, 'GET', 'user')
    if (not isinstance(actor, dict) or actor.get('type') != 'User'
            or type(actor.get('id')) is not int or actor['id'] != owner):
        raise PermissionError('closeout credential owner mismatch')


def closeout_factory(goal, *, identity, body, checked, owner, token, transport=None):
    """Build the profile hook for one pinned goal and shared-account owner."""
    repo, number = goal['repository'], goal['issue_number']
    if (not isinstance(repo, str) or not REPOSITORY.fullmatch(repo)
            or type(number) is not int or number <= 0 or type(owner) is not int or owner <= 0
            or type(identity.get('repository_id')) is not int or identity['repository_id'] <= 0
            or not isinstance(identity.get('issue_node_id'), str) or not identity['issue_node_id']
            or not isinstance(checked, list) or not isinstance(body, str)
            or not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', token)):
        raise ValueError('invalid closeout approval')
    goal_digest = fingerprint(goal)
    identity_digest = fingerprint(identity)
    checked = list(checked)
    issue = f'repos/{repo}/issues/{number}'
    comments = issue + '/comments'
    pages = re.compile(re.escape(comments) + r'\?per_page=100&page=[1-9][0-9]*')
    send = transport or (lambda method, path, payload=None: _request(token, method, path, payload))

    def request(method, path, payload=None):
        if method == 'GET' and payload is None and (
                path in (issue, f'repos/{repo}/git/ref/heads/main') or pages.fullmatch(path)):
            return send(method, path)
        if (method == 'POST' and path == comments and isinstance(payload, dict)
                and set(payload) == {'body'} and isinstance(payload['body'], str)):
            return send(method, path, payload)
        if method == 'PATCH' and path == issue and payload == {'state': 'closed', 'state_reason': 'completed'}:
            return send(method, path, payload)
        raise PermissionError('outside closeout scope')

    def for_claim(claim, current_goal, current_identity, recovery):
        if (fingerprint(current_goal) != goal_digest or fingerprint(current_identity) != identity_digest
                or claim['repo'] != repo or type(claim['number']) is not int or claim['number'] != number
                or type(claim['owner']) is not int or claim['owner'] != owner):
            raise PermissionError('closeout approval changed')
        remote = GitHubIssueCloseout(current_goal, issue_node_id=current_identity['issue_node_id'],
                                     body=body, checked=checked, owner=owner, claim_id=claim['claim_id'],
                                     request=request, recovery=recovery)
        verify_token_owner(token, owner, transport=transport)
        return remote

    return for_claim
