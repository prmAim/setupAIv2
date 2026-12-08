"""Read-only Actions observation through an explicitly injected transport."""
import re
from urllib.parse import urlencode


class CIObservationError(ValueError):
    """Stable diagnostic emitted by the observer, never provider response text."""


class TimedCI:
    """Charge every observation to the controller's original CI window."""
    def __init__(self, ci, window):
        self.ci, self.window = ci, window
        self.binding, self.repository = ci.binding, ci.repository

    def observe(self, sha, base):
        return self.window.observe('main', [sha, base], lambda: self.ci.observe(sha, base),
                                   lambda row: row['status'] == 'success')


class MainCI:
    def __init__(self, repository, workflows, request):
        if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)
                or not workflows or any(type(key) is not int or key <= 0
                or not re.fullmatch(r'\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml', value)
                for key, value in workflows.items())):
            raise CIObservationError('invalid_ci_policy')
        self.repository, self.workflows, self.request = repository, dict(workflows), request
        self.binding = dict(repository=repository, workflows={str(k): v for k, v in workflows.items()})

    def observe(self, sha, branch):
        if not re.fullmatch('[0-9a-f]{40}', sha) or not isinstance(branch, str) or not branch:
            raise CIObservationError('invalid_ci_target')
        prefix = f'repos/{self.repository}/actions/runs'
        response = self.request(prefix + '?' + urlencode(dict(head_sha=sha, branch=branch, event='push', per_page=100)))
        if (not isinstance(response, dict) or not isinstance(response.get('workflow_runs'), list)
                or type(response.get('total_count')) is not int
                or response['total_count'] != len(response['workflow_runs'])):
            raise CIObservationError('ci_listing_incomplete')
        observations = []
        for workflow_id, path in self.workflows.items():
            matches = [r for r in response['workflow_runs'] if isinstance(r, dict) and r.get('workflow_id') == workflow_id]
            if not matches:
                raise CIObservationError('ci_missing')
            if len(matches) != 1:
                raise CIObservationError('ci_ambiguous')
            listed = matches[0]
            run_id = listed.get('id')
            if type(run_id) is not int or run_id <= 0:
                raise CIObservationError('ci_invalid_run')
            current = self.request(prefix + '/' + str(run_id))
            for row in (listed, current):
                if (not isinstance(row, dict) or row.get('id') != run_id
                        or row.get('workflow_id') != workflow_id or row.get('path') != path
                        or not isinstance(row.get('repository'), dict)
                        or row['repository'].get('full_name') != self.repository
                        or row.get('head_sha') != sha or row.get('head_branch') != branch
                        or row.get('event') != 'push' or type(row.get('run_attempt')) is not int
                        or row['run_attempt'] < 1
                        or row.get('html_url') != f'https://github.com/{self.repository}/actions/runs/{run_id}'):
                    raise CIObservationError('ci_binding_changed')
                if not isinstance(row.get('status'), str) or 'conclusion' not in row:
                    raise CIObservationError('ci_invalid_status')
            if current['run_attempt'] < listed['run_attempt']:
                raise CIObservationError('ci_attempt_regressed')
            observations.append({k: current[k] for k in ('id', 'workflow_id', 'path', 'head_sha',
                'head_branch', 'event', 'run_attempt', 'status', 'conclusion', 'html_url')})
        if any(r['status'] == 'completed' and r['conclusion'] != 'success' for r in observations):
            return dict(status='failure', reason='ci_not_successful', runs=observations)
        if all(r['status'] == 'completed' and r['conclusion'] == 'success' for r in observations):
            return dict(status='success', reason=None, runs=observations)
        if any(r['status'] not in ('completed', 'queued', 'in_progress', 'requested', 'waiting', 'pending')
               or r['status'] != 'completed' and r['conclusion'] is not None for r in observations):
            raise CIObservationError('ci_invalid_status')
        return dict(status='waiting', reason=None, runs=observations)
