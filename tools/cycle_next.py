"""Handoff after closeout, reusing selection and Recovery assignment boundaries."""
from tools.cycle_recovery import completion_ready, dispatch_next, fingerprint
from tools.select_issue import Diagnostic


class NextWork:
    def __init__(self, selector, receiver, authorize, *, allow_partial=False):
        if type(allow_partial) is not bool:
            raise ValueError('invalid_next_work_policy')
        # selector is the existing select_issue.select bound to trusted profile
        # and transport, not a model-produced candidate list.
        self.selector, self.receiver, self.authorize = selector, receiver, authorize
        self.binding = dict(allow_partial=allow_partial)

    def finish(self, recovery, run, progress):
        def save(**updates):
            progress.update(updates)
            return recovery.progress(run, progress)

        def stop(reason):
            return save(next_action='stop', stop_reason=reason)

        if progress.get('next_policy', self.binding) != self.binding:
            return stop('next_policy_changed')
        if not completion_ready(progress):
            return stop('completion_unconfirmed')
        progress['next_policy'] = self.binding
        if not progress['closeout']['complete'] and not self.binding['allow_partial']:
            return stop('partial_remaining')
        try:
            if not self.authorize():
                return stop('next_work_not_authorized')
            assignment = recovery.handoff(run)
            if assignment is None:
                selected = progress.get('selection')
                if selected is None:
                    selected = self.selector()
                    if not isinstance(selected, dict) or selected.get('status') not in ('selected', 'no_work'):
                        return stop('queue_observation_failed')
                    save(selection=selected)
                candidates = []
                if selected['status'] == 'selected':
                    expected = progress['binding']['expected']
                    number = selected.get('number')
                    if (selected.get('repo') != expected['repository'] or type(number) is not int or number <= 0):
                        return stop('next_issue_invalid')
                    if number == expected['issue_number']:
                        return stop('next_issue_repeats_current')
                    candidates = [dict(repository=selected['repo'], issue_number=number, ready=True,
                        run_id=fingerprint([run, selected['repo'], number])[:32])]
                if not self.authorize():
                    return stop('next_work_not_authorized')
                task = recovery.next_task(run, progress['binding']['expected']['repository'], candidates, merged=True)
            else:
                task = assignment['task']
            if task is None:
                if progress['selection']['status'] != 'no_work':
                    return stop('assignment_conflict')
                return save(next_action='no_work', stop_reason='queue_empty')
            save(task=task, next_action='dispatch', stop_reason=None)
            return dispatch_next(recovery, run, self.receiver, recheck=self.authorize)
        except PermissionError:
            return stop('next_work_not_authorized')
        except (ConnectionError, TimeoutError, Diagnostic, ValueError, KeyError, TypeError):
            return stop('queue_observation_failed')
