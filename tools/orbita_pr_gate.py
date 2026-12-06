"""One published Orbita pilot PR. All writes are controller-owned and journaled."""
import json
import re

from tools.cycle_closeout_https import _request
from tools.cycle_recovery import fingerprint
from tools.deerflow_engineering import CodexRequestDeadline, ModelPermissionMissing
from tools.orbita_pilot_worker import PilotStop
from tools.select_issue import Diagnostic, unique_object

CHECKS = ('checks', 'verify', 'scope / scope')
QUERY = """query($number:Int!) {
  repository(owner:"prmAim",name:"orbita") {
    nameWithOwner viewerPermission pullRequest(number:$number) {
      id number state isDraft reviewDecision mergeable mergeStateStatus
      headRefName headRefOid baseRefName baseRefOid headRepository { nameWithOwner }
      commits(last:1) { nodes { commit { oid tree { oid } } } }
      reviewThreads(first:100) { nodes { isResolved } pageInfo { hasNextPage } }
      mergedBy { login }
      mergeCommit { oid parents(first:3) { nodes { oid } } }
    }
  }
}"""
READY = """mutation($id:ID!) {
  markPullRequestReadyForReview(input:{pullRequestId:$id}) { pullRequest { id isDraft } }
}"""


def required_ci(head, page):
    rows = page['check_runs']
    if not isinstance(rows, list) or len(rows) != page['total_count'] or len(rows) > 100:
        return False
    suites = {name: set() for name in CHECKS}
    for row in rows:
        if row['name'] in CHECKS:
            if (row['head_sha'] != head or row['app']['id'] != 15368
                    or row['status'] != 'completed' or row['conclusion'] != 'success'):
                return False
            suite = row['check_suite']['id']
            if type(suite) is not int or suite <= 0 or suite in suites[row['name']]:
                return False
            suites[row['name']].add(suite)
    workflow_suites = suites['checks'] | suites['verify']
    return (len(suites['checks']) == len(suites['verify']) == 1
            and len(workflow_suites) == 2 and suites['scope / scope'] == workflow_suites)


def review_required(pr):
    if pr.get('reviewDecision', 'UNKNOWN') not in (None, 'APPROVED'):
        raise PilotStop('github_review_required')


class InvalidReviewVerdict(ValueError):
    """Only fixed diagnostic codes may leave this boundary."""


def _parse_review_verdict(raw, head):
    if not isinstance(raw, str):
        raise InvalidReviewVerdict('review_result_not_text')
    text = raw.strip()
    if not text or text == 'No response generated':
        raise InvalidReviewVerdict('review_result_empty')
    if text.startswith("```"):
        raise InvalidReviewVerdict('review_json_fenced')
    try:
        result = json.loads(text, object_pairs_hook=unique_object)
    except Diagnostic:
        raise InvalidReviewVerdict('review_json_duplicate_key') from None
    except (ValueError, RecursionError):
        raise InvalidReviewVerdict('review_json_invalid') from None
    if not isinstance(result, dict) or set(result) != {'approved', 'head', 'findings'}:
        raise InvalidReviewVerdict('review_verdict_keys_invalid')
    if result['head'] != head:
        raise InvalidReviewVerdict('review_verdict_head_mismatch')
    if type(result['approved']) is not bool:
        raise InvalidReviewVerdict('review_verdict_approved_type')
    if not isinstance(result['findings'], list):
        raise InvalidReviewVerdict('review_verdict_findings_type')
    if result['approved'] and result['findings']:
        raise InvalidReviewVerdict('review_verdict_conflicting_approval')
    try:
        json.dumps(result['findings'], allow_nan=False)
    except ValueError:
        raise InvalidReviewVerdict('review_json_nonfinite') from None
    return result


def review_verdict(raw, head):
    return _parse_review_verdict(raw, head)['approved']


def approved_result(raw, head):
    try:
        return review_verdict(raw, head)
    except (ValueError, TypeError, Diagnostic, RecursionError):
        return False

def check_rules(rules):
    if not isinstance(rules, list) or len(rules) >= 100:
        raise PilotStop('github_rules_unconfirmed')
    types = {row['type'] for row in rules}
    if not {'pull_request', 'required_status_checks'} <= types:
        raise PilotStop('github_rules_changed')
    checks = set()
    for row in rules:
        if row['type'] == 'pull_request':
            rule = row['parameters']
            if (rule['required_approving_review_count'] != 0 or rule['require_last_push_approval'] is not False
                    or rule['required_reviewers']):
                raise PilotStop('github_review_required')
            if 'merge' not in rule['allowed_merge_methods']:
                raise PilotStop('github_rules_changed')
        if row['type'] == 'required_status_checks':
            checks.update((item['context'], item['integration_id']) for item in row['parameters']['required_status_checks'])
    if checks != {(name, 15368) for name in CHECKS}:
        raise PilotStop('github_rules_changed')


def admission(pr, permission):
    review_required(pr)
    threads = pr['reviewThreads']
    if threads['pageInfo']['hasNextPage'] is not False or any(t['isResolved'] is not True for t in threads['nodes']):
        return 'github_discussion_unresolved'
    if (permission not in ('ADMIN', 'MAINTAIN', 'WRITE') or pr['state'] != 'OPEN'
            or pr['isDraft'] is not False or pr['mergeable'] != 'MERGEABLE'
            or pr['mergeStateStatus'] != 'CLEAN'):
        return 'github_merge_not_admitted'
    return 'ready'


class PublishedOrbitaPR:
    def __init__(self, token, *, transport=None):
        self.request = transport or (lambda method, path, payload=None: _request(token, method, path, payload))

    def graph(self, query, variables):
        result = self.request('POST', 'graphql', dict(query=query, variables=variables))
        if result.get('errors') or not result.get('data'):
            raise PilotStop('github_observation_unconfirmed')
        return result['data']

    def read(self, expected, run, revision):
        number = expected['pr']
        if (expected['repository'] != 'prmAim/orbita' or expected['issue_number'] != 64
                or type(number) is not int or number <= 0 or expected['base'] != 'main'
                or not re.fullmatch('[0-9a-f]{32}', run)
                or not re.fullmatch('[0-9a-f]{40}', expected['head'])):
            raise PilotStop('published_pr_changed')
        repo = self.graph(QUERY, dict(number=number))['repository']
        pr = repo['pullRequest']
        head = expected['head']
        if (repo['nameWithOwner'] != expected['repository'] or pr['number'] != number
                or (pr['headRepository'] or {}).get('nameWithOwner') != expected['repository']
                or pr['headRefName'] != 'setupai/64-' + run or pr['baseRefName'] != 'main'
                or pr['headRefOid'] != head or pr['commits']['nodes'] != [
                    dict(commit=dict(oid=head, tree=dict(oid=expected['tree'])))]
                or pr['state'] != 'MERGED' and pr['baseRefOid'] != revision):
            raise PilotStop('published_pr_changed')
        if pr['state'] == 'MERGED' and (
                (pr['mergedBy'] or {}).get('login') != 'prmAim'
                or (pr['mergeCommit'] or {}).get('parents', {}).get('nodes') != [dict(oid=revision), dict(oid=head)]):
            raise PilotStop('merge_parent_or_actor_changed')
        return pr, repo['viewerPermission']

    def checks(self, expected):
        path = 'repos/prmAim/orbita/commits/' + expected['head'] + '/check-runs?filter=latest&per_page=100'
        page = self.request('GET', path)
        if required_ci(expected['head'], page):
            return True
        rows = [row for row in page['check_runs'] if row['name'] in CHECKS]
        if any(row['status'] == 'completed' and row['conclusion'] != 'success' for row in rows):
            raise PilotStop('pr_ci_not_successful')
        # Project pending runs to success only to validate the complete set and its origins.
        projected = [row | dict(status='completed', conclusion='success')
                     if row['status'] in ('queued', 'in_progress', 'requested', 'waiting', 'pending')
                     and row.get('conclusion') is None else row for row in page['check_runs']]
        if not required_ci(expected['head'], page | dict(check_runs=projected)):
            raise PilotStop('pr_ci_unconfirmed')
        return False

    def merge(self, expected):
        path = f"repos/prmAim/orbita/pulls/{expected['pr']}/merge"
        self.request('PUT', path, dict(sha=expected['head'], merge_method='merge'))


def published_review(project, recovery, run, expected, goal, authorize):
    """Review the immutable two-file change, once, independently of engineering reviews."""
    profile = project.draft.profile
    candidate = json.loads(profile.pack(project.baseline, dict(project.files()), project.file_modes, expected['tree']))
    context = dict(expected, criteria=goal['criteria'], phase='review-published',
                   change={path: dict(before=project.baseline[path].decode(), after=text)
                           for path, text in candidate.items()})
    return review_exact_head(context, recovery, run, authorize, lambda: project.role)


def review_exact_head(context, recovery, run, authorize, load_role):
    """Run the controller-authorized published role, including initialization, under one durable intent."""
    head = context['head']
    key = run + ':published-review'
    binding = fingerprint(context)
    receipt = recovery.progress(key)
    if receipt and receipt.get('stage'):
        if receipt['binding'] != binding:
            raise PilotStop('published_review_binding_changed')
        raise PilotStop(receipt['reason'])
    def admitted_role():
        try:
            role = load_role()
            role.validate_phase('review-published', [])
            return role
        except Exception:
            raise PilotStop('published_review_admission_unconfirmed') from None

    if receipt is None:
        if authorize('review') is not True:
            raise PermissionError('authorization_revoked')
        initial = dict(binding=binding, head=head, stage='role_admission', reason='published_review_admission_unconfirmed')
        if not recovery.reserve_effect(key, binding, initial=initial):
            raise PilotStop('published_review_unconfirmed')

        def checkpoint(stage, reason):
            recovery.progress(key, dict(binding=binding, head=head, stage=stage, reason=reason))

        role = admitted_role()

        checkpoint('role_execution', 'published_review_outcome_unknown')
        try:
            artifact = role.execute('review-published', 'code-review', context, [])
        except ModelPermissionMissing:
            checkpoint('role_execution', 'orbita_model_permission_missing')
            raise PilotStop('orbita_model_permission_missing') from None
        except CodexRequestDeadline:
            checkpoint('role_execution', 'codex_request_deadline')
            raise PilotStop('codex_request_deadline') from None
        except Exception:
            raise PilotStop('published_review_outcome_unknown') from None

        checkpoint('role_response', 'published_review_response_invalid')
        try:
            if (artifact['head'] != head or artifact['role'] != 'review-published'
                    or not re.fullmatch('[0-9a-f]{64}', artifact['skill_digest'])):
                raise ValueError('invalid role artifact')
            verdict = _parse_review_verdict(artifact['result'], head)
            receipt = dict(binding=binding, role=artifact['role'], skill_digest=artifact['skill_digest'], **verdict)
        except InvalidReviewVerdict as error:
            checkpoint('role_response', str(error))
            raise PilotStop(str(error)) from None
        except (KeyError, TypeError, ValueError, RecursionError):
            checkpoint('role_response', 'review_artifact_invalid')
            raise PilotStop('review_artifact_invalid') from None
        recovery.progress(key, receipt)
    else:
        admitted_role()
    if (receipt['binding'] != binding or receipt['approved'] is not True
            or receipt['head'] != head or receipt['role'] != 'review-published'):
        raise PilotStop('published_review_not_approved')
    return receipt


class OrbitaMergeGate:
    """Bound to one publication receipt and the existing controller's journal."""
    def __init__(self, project, recovery, run, expected, goal, authorize):
        self.project, self.recovery, self.run = project, recovery, run
        self.expected, self.goal, self.authorize = expected, goal, authorize
        self.github = project.published_pr

    def read(self):
        return self.github.read(self.expected, self.run, self.project.draft.profile.revision)

    def review(self):
        pr, permission = self.read()
        if pr['state'] != 'OPEN' or permission not in ('WRITE', 'ADMIN', 'MAINTAIN'):
            raise PilotStop('github_merge_not_admitted')
        review_required(pr)
        check_rules(self.github.request('GET', 'repos/prmAim/orbita/rules/branches/main?per_page=100'))
        receipt = published_review(self.project, self.recovery, self.run, self.expected, self.goal, self.authorize)
        pr, permission = self.read()
        review_required(pr)
        if pr['isDraft'] is True:
            self.authorize('review')
            if pr['state'] != 'OPEN' or permission not in ('WRITE', 'ADMIN', 'MAINTAIN'):
                raise PilotStop('github_ready_not_admitted')
            if not self.recovery.reserve_effect(self.run + ':ready', fingerprint([self.expected, pr['id']])):
                raise PilotStop('github_ready_unconfirmed')
            self.github.graph(READY, dict(id=pr['id']))
        passed = self.github.checks(self.expected)
        pr, permission = self.read()
        decision = admission(pr, permission)
        return dict(role_review=receipt, github_review=pr.get('reviewDecision'), github_gate=decision, ci_passed=passed)

    def observe(self, bound):
        if bound != self.expected:
            raise PilotStop('published_pr_changed')
        pr, _ = self.read()
        merged = pr['state'] == 'MERGED'
        sha = (pr['mergeCommit'] or {}).get('oid')
        if merged and (not self.recovery.effect_reserved(self.run + ':merge', fingerprint(bound))
                       or not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{40}', sha)):
            raise PilotStop('merge_unconfirmed')
        return dict(bound, merged=merged, merge_commit=sha if merged else None)

    def merge(self, bound):
        if bound != self.expected:
            raise PilotStop('published_pr_changed')
        self.github.merge(bound)
