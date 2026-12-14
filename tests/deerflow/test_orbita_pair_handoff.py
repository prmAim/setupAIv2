"""Full production pair entry with external services replaced."""
from types import SimpleNamespace

from test_orbita_pair_closeout import closeout_fixture
from tools.orbita_pair_admission import launch_pair
from test_profile_cycle import Remote
from test_orbita_pair_it import approve
from test_orbita_pair_second_evidence import measurement_document
import pytest


def enable_second_publication(packet, ports, second, state, *, first_changed=False):
    from test_orbita_pair_publication import publication_ports
    base = 'e' * 40 if first_changed else packet['initial_revision']
    runs = [dict(id=i, workflow_id=int(k), path=v, repository=dict(full_name=packet['repository']),
        head_sha=base, head_branch='main', event='push', run_attempt=1,
        status='completed', conclusion='success', html_url=f'https://github.com/prmAim/orbita/actions/runs/{i}')
        for i, (k, v) in enumerate(packet['main_ci'].items(), 100)]
    original = ports.completion.request
    def request(method, path, payload=None):
        if '/actions/runs' in path:
            return dict(total_count=len(runs), workflow_runs=runs) if '?' in path else next(
                r for r in runs if path.endswith('/' + str(r['id'])))
        return original(method, path, payload)
    ports.completion.request = request
    baseline = ports.candidate['baseline']
    if first_changed:
        baseline = baseline | {packet['tasks'][0]['profile']['writable_files'][0]: b'class Changed {}\n'}
    _, _, _, _, published, _ = publication_ports(packet, ports, second, state, [], runs, number=21,
                                               base=base, baseline=baseline)
    return published


def test_completed_first_task_dispatches_before_second_admission(tmp_path, monkeypatch):
    packet, ports, remote, runners, state, calls, runs = closeout_fixture(tmp_path, monkeypatch)
    # The second task is selected by the controller from fresh GitHub reads.
    remote.followup = True
    original = ports.github
    def github(args):
        result = original(args)
        if '/issues?' in args[-1] and remote.issue['state'] == 'closed':
            return [[github(['--method', 'GET', 'repos/prmAim/orbita/issues/21'])]]
        if args[-1].endswith('/issues/21'):
            result = result | dict(state='open', comments=0, state_reason=None)
        if '/issues/21/comments?' in args[-1]:
            return [[]]
        return result
    ports.github = github
    result = launch_pair(packet, state, ports=ports)
    assert result['pair']['dispatches'] == 1
    assert result['pair']['results'][0]['completion']['closeout']['readback']['state_reason'] == 'completed'
    assert result['pair']['results'][0]['completion']['next_action'] == 'dispatched'


def unchanged_pair(tmp_path, monkeypatch, *, first_changed=False):
    packet, ports, first, runners, state, calls, runs = closeout_fixture(tmp_path, monkeypatch, changed=first_changed)
    ports.first_published = None
    if first_changed:
        from test_orbita_pair_publication import publication_ports
        _, _, _, _, ports.first_published, _ = publication_ports(packet, ports, first, state, calls, runs)
        ports.replacement = 'class Fixture {}\n'
    second = Remote(first.fixture, number=21)
    second.issue['repository'] = packet['repository']
    original = ports.github
    def github(args):
        path = args[-1]
        if '/issues/21' in path:
            answer = second.github(args)
            if path.endswith('/issues/21'):
                answer.update(state_reason=second.issue['state_reason'], updated_at='now')
            return answer
        if '/issues?' in path and first.issue['state'] == 'closed':
            return second.github(args)
        if path.endswith('/git/commits/' + packet['initial_revision']):
            return dict(sha=packet['initial_revision'], tree=dict(sha=packet['initial_tree']),
                        committer=dict(date=ports.candidate['parent_date']))
        if first_changed and path.endswith('/git/commits/' + 'e' * 40):
            return dict(sha='e' * 40, tree=dict(sha=ports.first_published['main_tree']),
                        committer=dict(date=ports.candidate['parent_date']))
        return original(args)
    ports.github = github
    ports.post = lambda repo, number, body: (first if number == 20 else second).post(repo, number, body)
    # No second inputs, synthetic predecessor, second goal or second factory is supplied.
    first_it = ports.it
    records = dict(grant=None, review=None)
    ports.it = SimpleNamespace(grant=lambda: records['grant'] if first.issue['state'] == 'closed' else first_it.grant(),
                              review=lambda: records['review'] if first.issue['state'] == 'closed' else first_it.review(),
                              runner=first_it.runner)
    original_completion = ports.completion.request
    def completion(method, path, payload=None):
        if '/issues/21' not in path:
            return original_completion(method, path, payload)
        if method == 'POST':
            second.comments.append(dict(id=55, body=payload['body'], user=dict(id=123),
                                        created_at='now', updated_at='now'))
            second.effects.append('comment')
            return second.comments[-1]
        if method == 'PATCH':
            second.issue.update(payload)
            second.effects.append('close')
            return github(['--method', 'GET', path])
        if '/comments?' in path:
            return [r | dict(issue_url='https://api.github.com/repos/prmAim/orbita/issues/21') for r in second.comments]
        return github(['--method', 'GET', path])
    ports.completion = SimpleNamespace(request=completion)
    return packet, ports, first, second, runners, state, records


def test_handoff_builds_second_candidate_without_operator_context_transfer(tmp_path, monkeypatch):
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'waiting_it', result
    assert result['candidate']['claim']['number'] == 21
    assert result['it']['context']['base_revision'] == packet['initial_revision']
    assert result['it']['context']['base_tree'] == packet['initial_tree']
    assert first.effects == ['claim', 'comment', 'close']
    assert second.effects == ['claim']
    assert len(runners) == 2


@pytest.mark.parametrize('first_changed', [False, True])
def test_second_unchanged_closes_pair_and_readback_has_both_results(tmp_path, monkeypatch, first_changed):
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch, first_changed=first_changed)
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    ports.evidence.read = lambda: None
    checked = launch_pair(packet, state, ports=ports)
    assert checked['status'] == 'partial', checked
    document = measurement_document(checked)
    ports.evidence.read = lambda: document
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    assert len(result['pair']['results']) == 2 and result['pair']['dispatches'] == 1
    assert [r['completion']['outcome'] for r in result['pair']['results']] == [
        'merged' if first_changed else 'no_changes', 'no_changes']
    assert result['completion']['verified_main'] == ('e' * 40 if first_changed else packet['initial_revision'])
    assert first.effects == second.effects == ['claim', 'comment', 'close']
    assert len(runners) == 4
    assert launch_pair(packet, state, ports=ports) == result


@pytest.mark.parametrize('gap,just_before,deadline', [(0, 5499, 5500), (5900, 10899, 10900)])
def test_second_window_is_fresh_but_gap_consumes_pair_time(tmp_path, monkeypatch, gap, just_before, deadline):
    from tools import orbita_pilot_worker as clock
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    now = [100]
    monkeypatch.setattr(clock, '_now', lambda: now[0])
    original = ports.github
    advanced = [False]
    def github(args):
        if '/git/commits/' in args[-1] and first.issue['state'] == 'closed' and not advanced[0]:
            now[0] += gap
            advanced[0] = True
        return original(args)
    ports.github = github
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'waiting_it', result
    assert [w['interval']['start'] for w in result['pair']['windows']] == [100, 100 + gap]
    assert result['pair']['pair_window']['start'] == 100
    now[0] = just_before
    assert launch_pair(packet, state, ports=ports)['status'] == 'waiting_it'
    now[0] = deadline
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['status'] == 'stopped', stopped
    assert len(runners) == 2 and second.effects == ['claim']


@pytest.mark.parametrize('damage', ['old-grant', 'main', 'profile'])
def test_second_requires_own_grant_current_main_and_profile(tmp_path, monkeypatch, damage):
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    old = dict(grant=ports.it.grant(), review=ports.it.review())
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    if damage == 'old-grant':
        records.update(old)
    elif damage == 'main':
        original = ports.github
        def github(args):
            answer = original(args)
            return answer | dict(sha='f' * 40) if args[-1].endswith('/commits/main') else answer
        ports.github = github
    else:
        packet['tasks'][1]['profile']['writable_files'].pop()
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert len(runners) == 2 and second.effects == ['claim']


@pytest.mark.parametrize('first_changed', [False, True])
def test_second_changed_result_publishes_on_confirmed_base(tmp_path, monkeypatch, first_changed):
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch, first_changed=first_changed)
    ports.replacement = 'class SecondChanged {}\n'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    ports.evidence.read = lambda: None
    checked = launch_pair(packet, state, ports=ports)
    assert checked['status'] == 'partial', checked
    document = measurement_document(checked)
    ports.evidence.read = lambda: document
    published = enable_second_publication(packet, ports, second, state, first_changed=first_changed)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    assert result['completion']['merge_commit'] == 'd' * 40
    assert first.effects == second.effects == ['claim', 'comment', 'close']
    assert published['effects'] == ['ref', 'pr', 'ready', 'merge']


def test_default_cli_publishes_second_changed_result_in_its_own_scope(tmp_path, monkeypatch):
    from pair_cli_fixture import cli_fixture
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    ports.replacement = 'class SecondChanged {}\n'
    invoke, write, calls = cli_fixture(tmp_path, monkeypatch, packet, ports, state)
    _, waiting = invoke()
    assert waiting['status'] == 'waiting_it', waiting.get('reason')
    approve(packet, waiting['it'], records)
    write('21-it-grant.json', records['grant'])
    write('21-it-review.json', records['review'])
    _, checked = invoke()
    write('21-evidence.json', measurement_document(checked))
    published = enable_second_publication(packet, ports, second, state)
    code, result = invoke()
    assert code == 0 and result['status'] == 'completed', result.get('reason')
    assert published['effects'] == ['ref', 'pr', 'ready', 'merge']
    assert next(payload for method, path, payload in calls if method == 'POST' and path.endswith('/pulls'))['title'] == 'Draft for issue 21'


@pytest.mark.parametrize('damage', ['incomplete', 'ci', 'findings', 'third-task'])
def test_first_refusal_or_foreign_selection_never_claims_second(tmp_path, monkeypatch, damage):
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    if damage == 'incomplete':
        ports.evidence.read = lambda: None
    elif damage == 'ci':
        original = ports.completion.request
        def request(method, path, payload=None):
            answer = original(method, path, payload)
            if '/actions/runs?' in path:
                answer['workflow_runs'][0]['head_sha'] = 'f' * 40
            return answer
        ports.completion.request = request
    elif damage == 'findings':
        ports.result_review = lambda context: dict(approved=False, binding=context['evidence_digest'],
            tree=context['tree'], findings=['Synthetic finding'])
    else:
        original = ports.github
        def github(args):
            answer = original(args)
            if '/issues?' in args[-1] and first.issue['state'] == 'closed':
                return [[row | dict(number=22) for row in answer[0]]]
            return answer
        ports.github = github
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == ('partial' if damage == 'incomplete' else 'stopped'), result.get('reason')
    assert second.effects == [] and result['pair']['dispatches'] == 0


def test_default_cli_builds_second_without_second_candidate_files(tmp_path, monkeypatch):
    from pair_cli_fixture import cli_fixture
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    invoke, write, calls = cli_fixture(tmp_path, monkeypatch, packet, ports, state)
    code, waiting = invoke()
    assert code == 0 and waiting['status'] == 'waiting_it', (waiting.get('reason'), first.effects, second.effects)
    assert waiting['candidate']['claim']['number'] == 21
    approve(packet, waiting['it'], records)
    write('21-it-grant.json', records['grant'])
    write('21-it-review.json', records['review'])
    code, checked = invoke()
    assert checked['status'] == 'partial', checked
    write('21-evidence.json', measurement_document(checked))
    code, result = invoke()
    assert code == 0 and result['status'] == 'completed', result
    assert first.effects == second.effects == ['claim', 'comment', 'close']
    assert invoke() == (code, result)


def test_second_correction_uses_own_operator_input_and_requires_new_it(tmp_path, monkeypatch):
    from pair_cli_fixture import cli_fixture
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    invoke, write, calls = cli_fixture(tmp_path, monkeypatch, packet, ports, state)
    _, waiting = invoke()
    assert waiting['status'] == 'waiting_it', waiting.get('reason')
    ports.replacement = 'class CorrectedSecond {}\n'
    write('21-corrections.json', [dict(tree=waiting['candidate']['tree'], feedback='Correct second candidate')])
    code, corrected = invoke()
    assert code == 0 and corrected['status'] == 'waiting_it', corrected.get('reason')
    assert corrected['candidate']['tree'] != waiting['candidate']['tree']
    assert corrected['it']['binding'] != waiting['it']['binding']
    assert len(runners) == 2 and second.effects == ['claim']


def test_cli_pair_resumes_in_new_process_without_repeating_dispatch_or_claim(tmp_path):
    import json
    import os
    import subprocess
    import sys
    script = r'''
import json, sys, tempfile
from pathlib import Path
import pytest
from test_orbita_pair_handoff import unchanged_pair
from pair_cli_fixture import cli_fixture
from test_orbita_pair_it import approve
from test_orbita_pair_second_evidence import measurement_document
root, phase = Path(sys.argv[1]), sys.argv[2]
with tempfile.TemporaryDirectory() as temporary, pytest.MonkeyPatch.context() as pins:
    local = root if phase == 'start' else Path(temporary)
    packet, ports, first, second, runners, state, records = unchanged_pair(local, pins)
    if phase == 'resume':
        saved = json.loads((root / 'services.json').read_text())
        for remote, data in zip((first, second), saved['remotes']):
            remote.issue, remote.comments, remote.effects = data['issue'], data['comments'], data['effects']
        state = root / 'entry.sqlite'
    invoke, write, calls = cli_fixture(local, pins, packet, ports, state)
    if phase == 'resume':
        approve(packet, saved['result']['it'], records)
        write('21-it-grant.json', records['grant'])
        write('21-it-review.json', records['review'])
    code, result = invoke()
    if phase == 'resume':
        assert result['status'] == 'partial', result
        write('21-evidence.json', measurement_document(result))
        code, result = invoke()
    snapshot = dict(result=result, remotes=[dict(issue=r.issue, comments=r.comments, effects=r.effects)
                                          for r in (first, second)])
    (root / 'services.json').write_text(json.dumps(snapshot))
    print(json.dumps(dict(status=result['status'], dispatches=result['pair']['dispatches'],
                         effects=[first.effects, second.effects])))
'''
    outputs = []
    for phase in ('start', 'resume'):
        process = subprocess.run([sys.executable, '-B', '-c', script, str(tmp_path), phase],
                                 env=os.environ.copy(), capture_output=True, text=True, timeout=120)
        assert process.returncode == 0, process.stderr[-4000:] + process.stdout[-2000:]
        outputs.append(json.loads(process.stdout.splitlines()[-1]))
    assert outputs[0]['status'] == 'waiting_it'
    assert outputs[1] == dict(status='completed', dispatches=1,
                              effects=[['claim', 'comment', 'close'], ['claim', 'comment', 'close']])


def test_revocation_retains_executed_grant_and_excludes_unverified_review(tmp_path, monkeypatch):
    import json
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    records['review'] = {'role': {'private': 'SENSITIVE-MARKER'}}
    waiting = launch_pair(packet, state, ports=ports)
    assert 'SENSITIVE-MARKER' not in json.dumps(waiting)
    approve(packet, waiting['it'], records)
    ports.evidence.read = lambda: None
    partial = launch_pair(packet, state, ports=ports)
    assert partial['status'] == 'partial'
    records.update(grant=None, review=None)
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['status'] == 'stopped'
    assert stopped['pair']['audit']['tasks'][1]['it_grant'] == partial['it']['grant']
    assert len(runners) == 4


def test_supervisor_does_not_publish_unverified_legacy_wait_review(tmp_path, monkeypatch):
    import json
    from tools.cycle_recovery import Recovery
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    assert waiting['status'] == 'waiting_it'
    recovery = Recovery(state)
    run = packet['tasks'][1]['run']
    for key in ('queue-it-wait:' + run, 'queue-admission:' + run):
        old = recovery.progress(key)
        old['it']['review'] = {'role': 'PRIVATE-LEGACY-INPUT'}
        recovery.progress(key, old)
    recovery.initial_progress('queue-window:' + packet['tasks'][0]['run'] + ':stop',
                              dict(run=run, reason='pilot_deadline_exceeded'))
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['status'] == 'stopped'
    assert 'PRIVATE-LEGACY-INPUT' not in json.dumps(stopped)
    assert launch_pair(packet, state, ports=ports) == stopped


def test_bad_interval_does_not_mask_stop(tmp_path, monkeypatch):
    from tools.cycle_recovery import Recovery
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    interval = waiting['pair']['windows'][1]
    Recovery(state).progress('orbita-window:' + interval['run'], dict(boot='pair-test'))
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['reason'] == 'pilot_clock_unconfirmed'
    assert stopped['pair']['audit']['tasks'][1]['remaining_seconds'] is None


def test_pair_report_exposes_counts_and_original_windows(tmp_path, monkeypatch):
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['pair']['counters'] == dict(claims=2, dispatches=1, publications=0, merges=0, closed=1)
    assert result['pair']['limits'] == packet['limits']
    assert len(result['pair']['windows']) == 2


@pytest.mark.parametrize('first_changed,second_changed', [(False, False), (False, True), (True, False), (True, True)])
def test_all_outcomes_start_from_clean_journal_through_default_cli(tmp_path, monkeypatch, first_changed, second_changed):
    from pair_cli_fixture import cli_fixture
    from test_orbita_pair_evidence import reports_for
    from tools.orbita_pair_admission import read_sources
    from tools.cycle_recovery import fingerprint
    packet, ports, first, second, runners, _, records = unchanged_pair(
        tmp_path, monkeypatch, first_changed=first_changed)
    # Discard the staging fixture's journal and all external history. The CLI
    # must perform both selections, claims, native model stages and IT itself.
    (tmp_path / 'clean').mkdir()
    state = tmp_path / 'clean' / 'controller.sqlite'
    assert not state.exists()
    for remote in (first, second):
        remote.comments.clear()
        remote.effects.clear()
        remote.issue.update(state='open', state_reason=None)
    runners.clear()
    ports.http_calls.clear()
    ports.review_contexts.clear()
    ports.replacements = {20: 'class Changed {}\n' if first_changed else 'class Fixture {}\n',
                          21: 'class SecondChanged {}\n' if second_changed else 'class Fixture {}\n'}
    packet['source_digest'] = fingerprint(read_sources(packet, ports.github))
    ports.permission()['packet'] = fingerprint(packet)
    invoke, write, calls = cli_fixture(tmp_path, monkeypatch, packet, ports, state)
    write('it-grant.json', None)
    write('it-review.json', None)
    write('evidence.json', None)
    code, waiting = invoke()
    assert code == 0 and waiting['status'] == 'waiting_it', waiting.get('reason')
    assert waiting['candidate']['claim']['number'] == 20 and runners == []
    approve(packet, waiting['it'], records)
    write('it-grant.json', records['grant'])
    write('it-review.json', records['review'])
    _, checked = invoke()
    assert checked['status'] == 'partial', checked.get('reason')
    write('evidence.json', reports_for(checked))
    code, waiting = invoke()
    assert code == 0 and waiting['status'] == 'waiting_it', waiting.get('reason')
    assert waiting['candidate']['claim']['number'] == 21
    assert waiting['it']['context']['base_revision'] == ('e' * 40 if first_changed else packet['initial_revision'])
    approve(packet, waiting['it'], records)
    write('21-it-grant.json', records['grant'])
    write('21-it-review.json', records['review'])
    _, checked = invoke()
    assert checked['status'] == 'partial', checked.get('reason')
    write('21-evidence.json', measurement_document(checked))
    if second_changed:
        enable_second_publication(packet, ports, second, state, first_changed=first_changed)
    code, result = invoke()
    assert code == 0 and result['status'] == 'completed', result.get('reason')
    assert first.effects == second.effects == ['claim', 'comment', 'close']
    assert len(runners) == 4
    assert result['pair']['counters'] == dict(claims=2, dispatches=1,
        publications=int(first_changed) + int(second_changed), merges=int(first_changed) + int(second_changed), closed=2)
    assert [r['completion']['outcome'] for r in result['pair']['results']] == [
        'merged' if first_changed else 'no_changes', 'merged' if second_changed else 'no_changes']
    assert invoke() == (code, result)


@pytest.mark.parametrize('damage', ['receiver', 'first-result', 'permission'])
def test_changed_handoff_binding_blocks_second_effects(tmp_path, monkeypatch, damage):
    from tools.cycle_recovery import Recovery
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    recovery = Recovery(state)
    if damage == 'receiver':
        recovery.progress('queue-receiver:' + packet['tasks'][0]['run'] + ':dispatch', 'foreign')
    elif damage == 'first-result':
        key = 'queue-admission:' + packet['tasks'][0]['run']
        saved = recovery.progress(key)
        saved['completion']['closeout']['readback']['main_sha'] = 'f' * 40
        recovery.progress(key, saved)
    else:
        ports.permission()['expires_at'] -= 1
    approve(packet, waiting['it'], records)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert len(runners) == 2 and second.effects == ['claim']
    assert launch_pair(packet, state, ports=ports) == result
    assert len(result['pair']['results']) == 2
    assert result['pair']['results'][1]['candidate'] == waiting['candidate']


def test_completed_second_restores_aggregate_without_live_permission(tmp_path, monkeypatch):
    from tools.cycle_recovery import Recovery
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    ports.evidence.read = lambda: None
    checked = launch_pair(packet, state, ports=ports)
    ports.evidence.read = lambda: measurement_document(checked)
    completed = launch_pair(packet, state, ports=ports)
    assert completed['status'] == 'completed', completed.get('reason')
    # Replay the last durable aggregate from before the completed admission was
    # written. Both real task completions remain intact in the journal.
    Recovery(state).progress('queue-pair-entry:' + packet['tasks'][0]['run'], waiting)
    def forbidden(*args):
        raise AssertionError('Historical readback must not consult live services')
    ports.permission = ports.github = ports.identity = forbidden
    restored = launch_pair(packet, state, ports=ports)
    assert restored == completed
    assert first.effects == second.effects == ['claim', 'comment', 'close']


def test_dispatched_first_restores_prior_completed_admission(tmp_path, monkeypatch):
    from tools.cycle_recovery import Recovery
    packet, ports, first, second, runners, state, records = unchanged_pair(tmp_path, monkeypatch)
    waiting = launch_pair(packet, state, ports=ports)
    recovery = Recovery(state)
    # The previous completed snapshot is real, saved immediately before dispatch.
    before = recovery.progress('queue-handoff-result:' + packet['tasks'][0]['run'])
    assert before['status'] == 'completed' and before['completion']['next_action'] == 'closeout_confirmed'
    recovery.progress('queue-admission:' + packet['tasks'][0]['run'], before)
    restored = launch_pair(packet, state, ports=ports)
    assert restored == waiting
    assert len(runners) == 2 and second.effects == ['claim']
