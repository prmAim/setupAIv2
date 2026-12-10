"""Fixed operator-owned inputs and GitHub transport for the pair worker CLI.

Provisioning these read-only mounts is a separate operator action. This module
never writes approvals, discovers credentials, starts services or grants IT.
"""
import base64
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

from tools import cycle_closeout_https as https
from tools.cycle_recovery import fingerprint
from tools.deerflow_skills import bundle_digest
from tools.orbita_operator_github import OperatorGitHub
from tools.orbita_operator_queue import ScopeStop
from tools.orbita_pair_admission import check_permission, operator_identity
from tools.project_gate import tree_id
from tools.select_issue import unique_object


ROOT = Path('/operator/pair')
TOKEN_PATH = Path('/run/secrets/orbita-github')
BUNDLE = Path('/bundle')


def private_bytes(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 128 * 1024 * 1024):
            raise ScopeStop('queue_private_input_invalid')
        return stream.read()


def default_pair_ports(packet, *, task=None, base=None, candidate=None):
    task = task or packet['tasks'][0]
    revision, tree = base or (packet['initial_revision'], packet['initial_tree'])
    if not ROOT.exists():
        return None
    if (os.name != 'posix' or ROOT.resolve() != ROOT or not ROOT.is_dir()
            or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077):
        raise ScopeStop('queue_private_input_invalid')

    def read(name):
        return json.loads(private_bytes(ROOT / name), object_pairs_hook=unique_object)

    def permission():
        return read('approval.json')

    def identity():
        deployed = read('runtime.json')
        if (deployed['operator_commit'] != os.environ.get('SETUPAIV2_QUEUE_OPERATOR_COMMIT')
                or deployed['runtime_image'] != os.environ.get('SETUPAIV2_QUEUE_RUNTIME_IMAGE')
                or deployed['skills_bundle'] != bundle_digest(BUNDLE)):
            raise ScopeStop('queue_operator_identity_changed')
        return deployed

    expected = operator_identity(packet)
    def guard():
        check_permission(packet, permission())
        if identity() != expected:
            raise ScopeStop('queue_operator_identity_changed')

    guard()  # No credential or transport is touched without this admission.
    if candidate is None:
        inputs = read('candidate.json')
        if (inputs['packet'] != fingerprint(packet) or inputs['goal']['issue_number'] != task['issue']
                or inputs['goal']['revision'] != revision):
            raise ScopeStop('queue_adapter_inputs_changed')
        encoded = read('base.json')
        if (not isinstance(encoded, dict) or set(encoded) != {'files', 'modes'}
                or not isinstance(encoded['files'], dict) or not isinstance(encoded['modes'], dict)
                or any(not isinstance(p, str) or not isinstance(data, str) for p, data in encoded['files'].items())):
            raise ScopeStop('queue_adapter_inputs_changed')
        baseline = {p: base64.b64decode(data, validate=True) for p, data in encoded['files'].items()}
        if tree_id(baseline, encoded['modes']) != tree:
            raise ScopeStop('queue_adapter_inputs_changed')
        candidate = dict(baseline=baseline, modes=encoded['modes'], goal=inputs['goal'],
            issue_body=private_bytes(ROOT / 'issue.md').decode(), bundle=BUNDLE,
            parent_date=inputs['parent_date'], corrections=inputs.get('corrections', []))
    if (candidate['goal']['issue_number'] != task['issue'] or candidate['goal']['revision'] != revision
            or tree_id(candidate['baseline'], candidate['modes']) != tree):
        raise ScopeStop('queue_adapter_inputs_changed')
    token = private_bytes(TOKEN_PATH).decode().strip()
    prefix = 'repos/' + packet['repository']
    claim_path = prefix + '/issues/' + str(task['issue']) + '/comments'
    marker = f'<!-- setupai:claim v1 {packet["repository"]}#{task["issue"]} {task["run"]} {packet["owner"]} -->'
    owner_verified = False
    from tools.orbita_pair_routes import PublicationRoutes
    publication_routes = PublicationRoutes(packet, task=task, base=(revision, tree))

    def request(method, path, payload=None, *, completion=False, publication=False):
        nonlocal owner_verified
        guard()
        if not owner_verified:
            https.verify_token_owner(token, packet['owner'], transport=lambda method, path:
                                     https._request(token, method, path))
            guard()
            owner_verified = True
        if publication:
            allowed = publication_routes.allows(method, path, payload)
        elif method == 'GET':
            allowed = path == 'user' or path == prefix or path.startswith(prefix + '/')
        elif method == 'POST' and path == 'graphql':
            variables = payload['variables']
            allowed = (variables.get('owner') == 'prmAim' and variables.get('repo') == 'orbita'
                       and variables.get('number') in (20, 21))
        else:
            allowed = method == 'POST' and path == claim_path and payload == dict(body=marker)
            if completion:
                allowed = (
                    method == 'POST' and path == claim_path
                    and isinstance(payload, dict) and set(payload) == {'body'}
                    and isinstance(payload['body'], str) and (payload['body'].startswith(
                        'Result without changes; verified main ' + revision + '\n<!-- setupai:report ')
                        or changed_report(payload['body']))
                    or method == 'PATCH' and path == prefix + '/issues/' + str(task['issue'])
                    and payload == dict(state='closed', state_reason='completed'))
        if not allowed or '..' in path or '\\' in path:
            raise ScopeStop('queue_github_route_denied')
        result = https._request(token, method, path, payload)
        if publication:
            publication_routes.observe(method, path, payload, result)
        guard()
        return result

    def changed_report(body):
        import re
        return re.match(r'\[PR #[1-9][0-9]*\]\(https://github\.com/prmAim/orbita/pull/[1-9][0-9]*\); '
                        r'merge [a-f0-9]{40}\n<!-- setupai:report [a-f0-9]{64} -->\n', body) is not None

    source = OperatorGitHub(request, packet['owner'])
    def post(repo, number, body):
        if repo != packet['repository'] or number != task['issue'] or body != marker:
            raise ScopeStop('queue_github_route_denied')
        return request('POST', claim_path, dict(body=body))

    def optional(name):
        try:
            return read(('21-' if task['issue'] == 21 else '') + name)
        except FileNotFoundError:
            return None

    if task['issue'] == 21:
        corrections = optional('corrections.json')
        candidate = candidate | dict(corrections=[] if corrections is None else corrections)

    from tools.verify_orbita_postgres import run_reviewed
    it = SimpleNamespace(grant=lambda: optional('it-grant.json'),
                         review=lambda: optional('it-review.json'), runner=run_reviewed)
    return SimpleNamespace(permission=permission, identity=identity, github=source.read,
                           post=post, candidate=candidate, it=it,
                           evidence=SimpleNamespace(read=lambda: optional('evidence.json')),
                           publication=SimpleNamespace(request=lambda method, path, payload=None:
                               request(method, path, payload, publication=True)),
                           completion=SimpleNamespace(request=lambda method, path, payload=None:
                               request(method, path, payload, completion=True)))
