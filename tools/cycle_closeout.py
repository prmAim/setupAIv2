"""Criteria-bound Issue closeout. No live transport or implicit write authority."""
import json

from tools.cycle_recovery import canonical, fingerprint


class CloseoutConflict(ValueError):
    """Stable controller diagnostic without remote payloads."""


class IssueCloseout:
    def __init__(self, goal, evidence, remote, authorize):
        self.goal = json.loads(canonical(goal))
        self.evidence = json.loads(canonical(evidence))
        self.remote, self.authorize = remote, authorize
        self.binding = fingerprint(['comment-report-v1', goal, evidence])

    def finish(self, recovery, run, progress):
        """Caller holds claim lock; authorize rechecks current ownership/policy."""
        expected = progress['binding']['expected']
        state = progress.get('closeout', {})

        def save(**updates):
            progress.update(updates)
            return recovery.progress(run, progress)

        def stop(reason):
            return save(next_action='stop', stop_reason=reason)

        if (expected['repository'] != self.goal.get('repository')
                or expected.get('issue_number') != self.goal.get('issue_number')
                or expected['goal'] != fingerprint(self.goal)
                or state.get('binding', self.binding) != self.binding):
            return stop('closeout_binding_changed')
        criteria = self.goal.get('criteria')
        sha = progress['merge_commit']
        if (not isinstance(criteria, list) or not criteria
                or any(not isinstance(c, str) or not c for c in criteria)
                or len(set(criteria)) != len(criteria) or set(self.evidence) != set(criteria)):
            return stop('criteria_evidence_incomplete')
        for criterion in criteria:
            proof = self.evidence[criterion]
            if (not isinstance(proof, dict) or type(proof.get('met')) is not bool
                    or proof.get('sha') != sha or not isinstance(proof.get('urls'), list)
                    or not proof['urls'] or any(not isinstance(url, str) or not url for url in proof['urls'])
                    or not isinstance(proof.get('remainder'), str)
                    or not proof['met'] and not proof['remainder'].strip()):
                return stop('criteria_evidence_incomplete')
        checked = [c for c in criteria if self.evidence[c]['met']]
        remaining = {c: self.evidence[c]['remainder'] for c in criteria if c not in checked}
        summary = '\n'.join([f"[PR #{expected['pr']}](https://github.com/{expected['repository']}/pull/{expected['pr']}); merge {sha}",
            f"<!-- setupai:report {fingerprint([run, self.binding, sha])} -->",
            *[f"- [{'x' if c in checked else ' '}] {c}: " + ', '.join(self.evidence[c]['urls'])
              + (f"; remains: {remaining[c]}" if c in remaining else '') for c in criteria],
            'CI: ' + ', '.join(r['html_url'] for r in progress['main_ci']['runs'])])
        state = state | dict(format='comment-report-v1', binding=self.binding, prepared=dict(checked=checked, remaining=remaining,
            summary=summary, merge_commit=sha), receipts=state.get('receipts', {}))
        progress['closeout'] = state
        save(next_action='write_closeout', stop_reason=None)

        def observe():
            current = self.remote.read(self.goal)
            if (current['repository'] != self.goal['repository']
                    or current['issue_number'] != self.goal['issue_number']):
                raise CloseoutConflict('issue_binding_changed')
            if current['main_sha'] != sha:
                state['observed_main'] = current['main_sha']
                raise CloseoutConflict('main_changed')
            if current['revision'] != self.goal['revision'] or current['criteria'] != criteria:
                raise CloseoutConflict('criteria_changed')
            if 'initial_checked' not in state:
                state['initial_checked'] = list(current['checked'])
                save()
            if state['initial_checked'] != current['checked']:
                raise CloseoutConflict('criteria_readback_changed')
            return current

        actions = [('comment', dict(body=summary))]
        if not remaining:
            actions.append(('close', dict(state='closed', state_reason='completed')))
        try:
            for kind, payload in actions:
                current = observe()
                operation = run + ':closeout:' + kind
                binding = fingerprint([self.binding, kind, payload, sha])
                receipt = self.remote.find(operation)
                if receipt is None:
                    if not self.authorize():
                        return stop('closeout_read_only')
                    if getattr(self.remote, 'conditional_writes', False) is not True:
                        return stop('conditional_write_unavailable')
                    if current['state'] != 'open':
                        return stop('issue_state_changed')
                    if not recovery.reserve_effect(operation, binding):
                        return stop('closeout_unconfirmed')
                    guard = {k: current[k] for k in ('repository', 'issue_number', 'version',
                             'main_sha', 'revision', 'state')}
                    try:
                        self.remote.apply(kind, operation, binding, guard, payload)
                    except (ConnectionError, TimeoutError):
                        pass
                    receipt = self.remote.find(operation)
                if not isinstance(receipt, dict) or receipt.get('binding') != binding:
                    return stop('closeout_unconfirmed')
                state['receipts'][kind] = receipt
                save()
            current = observe()
            if (current['state'] != ('open' if remaining else 'closed')
                    or not remaining and current['state_reason'] != 'completed'):
                return stop('closeout_readback_changed')
            state['readback'] = current
            state['complete'] = not remaining
            if not self.authorize():
                return stop('closeout_read_only')
            return save(next_action='closeout_confirmed', stop_reason=None)
        except PermissionError:
            return stop('closeout_read_only')
        except (ConnectionError, TimeoutError):
            return stop('closeout_observation_failed')
        except CloseoutConflict as error:
            return stop(str(error))
        except (ValueError, KeyError, TypeError):
            return stop('closeout_conflict')
