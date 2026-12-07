"""Criteria-bound Issue closeout. No live transport or implicit write authority."""
import json

from tools.cycle_recovery import canonical, fingerprint, completion_sha


class CloseoutConflict(ValueError):
    """Stable controller diagnostic without remote payloads."""


def operation_binding(closeout_binding, kind, payload, merge_sha):
    return fingerprint([closeout_binding, kind, payload, merge_sha])


class IssueCloseout:
    def __init__(self, goal, evidence, remote, authorize, *, owner):
        self.goal = json.loads(canonical(goal))
        self.evidence = json.loads(canonical(evidence))
        self.remote, self.authorize = remote, authorize
        self.owner = owner
        self.binding = fingerprint(['comment-report-v1', goal, evidence])

    def finish(self, recovery, run, progress):
        """Caller holds claim lock; authorize rechecks current ownership/policy."""
        expected = progress['binding']['expected']
        state = progress.get('closeout', {})
        journaled = getattr(self.remote, 'journaled_writes', False) is True

        def save(**updates):
            progress.update(updates)
            return recovery.progress(run, progress)

        def stop(reason):
            return save(next_action='stop', stop_reason=reason)

        def conflict(reason):
            if journaled:
                state['conflict'] = reason
            return stop(reason)

        if state.get('conflict'):
            return stop(state['conflict'])
        if (expected['repository'] != self.goal.get('repository')
                or expected.get('issue_number') != self.goal.get('issue_number')
                or expected['goal'] != fingerprint(self.goal)
                or state.get('binding', self.binding) != self.binding):
            return stop('closeout_binding_changed')
        if state and state.get('journaled_writes', False) != journaled:
            return stop('closeout_binding_changed')
        criteria = self.goal.get('criteria')
        sha = completion_sha(progress)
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
                    or not isinstance(proof.get('details', ''), str)
                    or not proof['met'] and not proof['remainder'].strip()):
                return stop('criteria_evidence_incomplete')
        checked = [c for c in criteria if self.evidence[c]['met']]
        remaining = {c: self.evidence[c]['remainder'] for c in criteria if c not in checked}
        marker = f"<!-- setupai:report {fingerprint([run, self.binding, sha])} -->"
        unchanged = progress.get('outcome') == 'no_changes'
        title = (f'Completed without changes; verified main {sha}' if unchanged else
                 f"[PR #{expected['pr']}](https://github.com/{expected['repository']}/pull/{expected['pr']}); merge {sha}")
        summary = '\n'.join([title,
            marker,
            *[f"- [{'x' if c in checked else ' '}] {c}: " + ', '.join(self.evidence[c]['urls'])
              + ('; ' + self.evidence[c]['details'] if self.evidence[c].get('details') else '')
              + (f"; remains: {remaining[c]}" if c in remaining else '') for c in criteria],
            'CI: ' + ', '.join(r['html_url'] for r in progress['main_ci']['runs'])])
        state = state | dict(format='comment-report-v1', binding=self.binding, prepared=dict(checked=checked, remaining=remaining,
            summary=summary, **({'verified_main': sha} if unchanged else {'merge_commit': sha})), receipts=state.get('receipts', {}))
        progress['closeout'] = state
        if journaled:
            state['journaled_writes'] = True
        save(next_action='write_closeout', stop_reason=None)

        def reports():
            return [r for r in self.remote.report_comments(self.goal) if marker in r['body']]

        def check_report():
            matches = reports()
            if len(matches) != 1:
                raise CloseoutConflict('report_unconfirmed')
            row = matches[0]
            if (type(row['id']) is not int or row['id'] <= getattr(self.remote, 'claim_id', 0)
                    or type(row['user']['id']) is not int or row['user']['id'] != self.owner
                    or row['body'] != summary or state.get('comment_id', row['id']) != row['id']):
                raise CloseoutConflict('report_unconfirmed')
            state['comment_id'] = row['id']

        def find_receipt(kind, operation, binding):
            receipt = self.remote.find(operation)
            if journaled and receipt is not None and not recovery.effect_reserved(operation, binding):
                raise CloseoutConflict('closeout_unconfirmed')
            if (receipt is None and kind == 'comment' and recovery.effect_reserved(operation, binding)
                    and reports()):
                check_report()
                return dict(binding=binding, comment_id=state['comment_id'])
            return receipt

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
            if journaled:
                if not isinstance(current.get('body'), str):
                    raise CloseoutConflict('issue_body_unavailable')
                body_digest = fingerprint(current['body'])
                if 'initial_checked' in state and state.get('body_digest') != body_digest:
                    raise CloseoutConflict('issue_body_changed')
                state['body_digest'] = body_digest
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
                binding = operation_binding(self.binding, kind, payload, sha)
                receipt = find_receipt(kind, operation, binding)
                if receipt is None:
                    if not self.authorize():
                        return stop('closeout_read_only')
                    if not journaled and getattr(self.remote, 'conditional_writes', False) is not True:
                        return stop('conditional_write_unavailable')
                    if current['state'] != 'open':
                        return conflict('issue_state_changed')
                    guard = {k: current[k] for k in ('repository', 'issue_number', 'version',
                             'main_sha', 'revision', 'state')}
                    if journaled:
                        if observe() != current:
                            return conflict('closeout_conflict')
                    if kind == 'comment' and reports():
                        return stop('closeout_unconfirmed')
                    if kind == 'close':
                        check_report()
                    if not recovery.reserve_effect(operation, binding):
                        return stop('closeout_unconfirmed')
                    try:
                        self.remote.apply(kind, operation, binding, guard, payload)
                    except (ConnectionError, TimeoutError):
                        pass
                    if journaled:
                        if not self.authorize():
                            return stop('closeout_read_only')
                        after = observe()
                        if (kind == 'comment' and after['state'] != 'open'
                                or kind == 'close' and (after['state'], after['state_reason']) != ('closed', 'completed')):
                            return conflict('closeout_readback_changed')
                    receipt = find_receipt(kind, operation, binding)
                if not isinstance(receipt, dict) or receipt.get('binding') != binding:
                    return stop('closeout_unconfirmed')
                check_report()
                state['receipts'][kind] = receipt
                save()
            current = observe()
            if (current['state'] != ('open' if remaining else 'closed')
                    or not remaining and current['state_reason'] != 'completed'):
                return conflict('closeout_readback_changed')
            state['readback'] = current
            state['complete'] = not remaining
            if not self.authorize():
                return stop('closeout_read_only')
            check_report()
            return save(next_action='closeout_confirmed', stop_reason=None)
        except PermissionError:
            return stop('closeout_read_only')
        except (ConnectionError, TimeoutError):
            return stop('closeout_observation_failed')
        except CloseoutConflict as error:
            return conflict(str(error))
        except (ValueError, KeyError, TypeError):
            return stop('closeout_conflict')
