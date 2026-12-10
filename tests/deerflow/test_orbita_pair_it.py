"""IT waiting and execution through the normal pair entry, with external IO replaced."""
from types import SimpleNamespace
import pytest

from test_orbita_pair_candidate import pair_fixture
from tools.orbita_pair_admission import launch_task as launch_pair
from tools.cycle_recovery import fingerprint
from tools.project_gate import tree_id


def it_fixture(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, edited = pair_fixture(tmp_path, monkeypatch)
    records = dict(grant=None, review=None)
    ports.it = SimpleNamespace(grant=lambda: records['grant'], review=lambda: records['review'],
                               runner=runner_for(packet, runners))
    return packet, ports, remote, runners, records


def runner_for(packet, runners):
    def runner(files, modes, commands, *, deadline, admission):
        tree = tree_id(files, modes)
        admission.check(tree, commands, packet['runner_image'])
        runners.append(commands)
        rows = [dict(kind='failsafe-reports' if p.endswith('IT.java') else 'surefire-reports',
            name='TEST-' + p.removeprefix('backend/src/test/java/').removesuffix('.java').replace('/', '.') + '.xml',
            tests=1, failures=0, errors=0, skipped=0) for p in files
            if p.startswith('backend/src/test/java/') and p.endswith(('Test.java', 'IT.java'))]
        directory, argv = commands[0]
        return dict(status='passed', tree=tree, image=packet['runner_image'], tracked_inputs_unchanged=True,
            network='orbita-it-' + 'a' * 32, container='c' * 64,
            stages=[dict(directory=directory, command=list(argv), exit=0, missing_classes=[], test_reports=rows)])
    return runner


def approve(packet, request, records, *, start=100, end=3700):
    records['review'] = dict(binding=request['binding'], approved=True, independent=True,
        reviewer_run='3' * 32, role='it-safety', skills_bundle=packet['skills_bundle'], findings=[], tests_preserved=True)
    records['grant'] = dict(binding=request['binding'], authorized=True, owner=packet['owner'],
        clock_id='pair-test', issued_at=start, expires_at=end, review_digest=fingerprint(records['review']))


def test_waiting_exposes_exact_candidate_and_resumes_without_effects(tmp_path, monkeypatch):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    first = launch_pair(packet, state, ports=ports)
    assert first['status'] == 'waiting_it', first
    assert first['it']['context']['tree'] == first['candidate']['tree']
    assert first['it']['context']['claim'] == first['candidate']['claim']
    assert first['it']['context']['changed'] == first['candidate']['changed_paths']
    assert first['it']['review'] is None
    assert launch_pair(packet, state, ports=ports) == first
    assert len(ports.http_calls) == 4 and remote.effects == ['claim'] and runners == []


def test_exact_grant_runs_both_stages_and_reads_back_without_reexecution(tmp_path, monkeypatch):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'it_passed', result
    assert len(result['it']['checks']['reports']) == 2 and len(runners) == 2
    assert result['it']['review'] == records['review']
    assert result['closed_stages'] == ['publication', 'closeout', 'handoff']
    assert launch_pair(packet, state, ports=ports) == result
    assert len(runners) == 2 and remote.effects == ['claim'] and len(ports.http_calls) == 4


@pytest.mark.parametrize('stale_grant', [False, True])
def test_corrected_tree_requires_its_own_grant_and_stage_receipts(tmp_path, monkeypatch, stale_grant):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    checked = launch_pair(packet, state, ports=ports)
    assert checked['status'] == 'it_passed'
    ports.candidate['corrections'] = [dict(tree=checked['candidate']['tree'], feedback='Fix candidate')]
    ports.replacement = 'class Corrected {}\n'
    if not stale_grant:
        records.update(grant=None, review=None)
    corrected = launch_pair(packet, state, ports=ports)
    assert len(runners) == 2
    if stale_grant:
        assert corrected['status'] == 'stopped', corrected
        assert corrected['candidate']['tree'] != checked['candidate']['tree'], corrected
        assert corrected['it']['context']['tree'] == corrected['candidate']['tree']
        return
    assert corrected['status'] == 'waiting_it', corrected
    assert corrected['it']['binding'] != waiting['it']['binding']
    approve(packet, corrected['it'], records)
    assert launch_pair(packet, state, ports=ports)['status'] == 'it_passed'
    assert len(runners) == 4 and remote.effects == ['claim']


@pytest.mark.parametrize('change', ['tree', 'issue', 'claim', 'reviewer', 'self-review', 'tests', 'revoked',
                                   'clock', 'too-long', 'task-remainder', 'launch-remainder'])
def test_foreign_or_invalid_permission_stops_durably(tmp_path, monkeypatch, change):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    if change == 'launch-remainder':
        ports.permission()['expires_at'] = 2000
    state = tmp_path / 'entry.sqlite'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    grant = records['grant']
    if change in ('tree', 'issue', 'claim'):
        import copy
        foreign = copy.deepcopy(waiting['it']['context'])
        if change == 'tree':
            foreign['tree'] = 'f' * 40
        else:
            foreign['claim']['number' if change == 'issue' else 'claim_id'] += 1
        grant['binding'] = fingerprint(foreign)
    elif change == 'reviewer':
        records['review']['reviewer_run'] = '4' * 32
    elif change in ('self-review', 'tests'):
        records['review'].update({'reviewer_run': packet['tasks'][0]['run']} if change == 'self-review'
                                 else {'tests_preserved': False})
        grant['review_digest'] = fingerprint(records['review'])
    elif change == 'revoked':
        grant['authorized'] = False
    elif change == 'clock':
        grant['clock_id'] = 'other-boot'
    elif change == 'too-long':
        grant['expires_at'] = 3701
    elif change == 'task-remainder':
        monkeypatch.setattr('tools.orbita_pilot_worker._now', lambda: 3000)
        grant.update(issued_at=3000, expires_at=6600)
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['status'] == 'stopped', stopped
    if change == 'launch-remainder':
        assert stopped['reason'] == 'queue_it_grant_outside_window', stopped
    approve(packet, waiting['it'], records)
    assert launch_pair(packet, state, ports=ports) == stopped
    assert remote.effects == ['claim'] and runners == []


@pytest.mark.parametrize('now, passed', [(3699.999, True), (3700, False), (5499.999, True), (5500, False)])
def test_wait_and_grant_use_original_boundaries(tmp_path, monkeypatch, now, passed):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records, start=2000 if now > 4000 else 100,
            end=5500 if now > 4000 else 3700)
    monkeypatch.setattr('tools.orbita_pilot_worker._now', lambda: now)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == ('it_passed' if passed else 'stopped'), result
    assert len(runners) == (2 if passed else 0)


@pytest.mark.parametrize('failure', ['lost', 'full-failed', 'revoke', 'expiry', 'clock', 'review'])
def test_inflight_failure_is_terminal_and_keeps_targeted_evidence(tmp_path, monkeypatch, failure):
    packet, ports, remote, runners, records = it_fixture(tmp_path, monkeypatch)
    state = tmp_path / 'entry.sqlite'
    waiting = launch_pair(packet, state, ports=ports)
    approve(packet, waiting['it'], records)
    runner = ports.it.runner
    def interrupted(*args, **kwargs):
        report = runner(*args, **kwargs)
        if len(runners) == 1:
            return report
        if failure == 'lost':
            raise OSError('SECRET lost response')
        if failure == 'full-failed':
            report['status'] = 'failed'
            report['stages'][0]['exit'] = 1
        elif failure == 'revoke':
            records['grant']['authorized'] = False
        elif failure == 'expiry':
            monkeypatch.setattr('tools.orbita_pilot_worker._now', lambda: 3700)
        elif failure == 'clock':
            monkeypatch.setattr('tools.orbita_pilot_worker._clock_id', lambda: 'reboot')
        elif failure == 'review':
            records['review']['reviewer_run'] = '4' * 32
        return report
    ports.it.runner = interrupted
    stopped = launch_pair(packet, state, ports=ports)
    assert stopped['status'] == 'stopped', stopped
    if failure == 'lost':
        assert stopped['reason'] == 'queue_it_outcome_unknown', stopped
    assert stopped['it']['stages'][0]['report']['status'] == 'passed', stopped
    assert stopped['it']['stages'][0]['stage'] == 'targeted'
    assert 'SECRET' not in str(stopped)
    approve(packet, waiting['it'], records)
    monkeypatch.setattr('tools.orbita_pilot_worker._now', lambda: 100)
    monkeypatch.setattr('tools.orbita_pilot_worker._clock_id', lambda: 'pair-test')
    assert launch_pair(packet, state, ports=ports) == stopped
    assert len(runners) == 2 and remote.effects == ['claim']


def process_worker(root, action, now=100):
    import contextlib
    import io
    import json
    import os
    from pathlib import Path
    import tempfile
    from tools import orbita_operator
    with tempfile.TemporaryDirectory(dir=root) as scratch, pytest.MonkeyPatch.context() as patch:
        packet, ports, remote, runners, records = it_fixture(Path(scratch), patch)
        patch.setattr('tools.orbita_pilot_worker._now', lambda: now)
        if action == 'reboot':
            patch.setattr('tools.orbita_pilot_worker._clock_id', lambda: 'new-boot')
        remote_file = root / 'remote.json'
        if remote_file.exists():
            saved = json.loads(remote_file.read_text())
            remote.comments, remote.effects = saved['comments'], saved['effects']
        post = ports.post
        def durable_post(*args):
            response = post(*args)
            remote_file.write_text(json.dumps(dict(comments=remote.comments, effects=remote.effects)))
            return response
        ports.post = durable_post
        previous = root / 'result.json'
        if action in ('approve', 'crash', 'resume'):
            prior = json.loads(previous.read_text())
            approve(packet, prior['it'], records)
        if action == 'correct-after-crash':
            prior = json.loads(previous.read_text())
            ports.candidate['corrections'] = [dict(tree=prior['candidate']['tree'], feedback='Correction')]
            ports.replacement = 'class Corrected {}\n'
        calls = root / 'runner-calls.json'
        runner = ports.it.runner
        def durable_runner(*args, **kwargs):
            history = json.loads(calls.read_text()) if calls.exists() else []
            history.append('it')
            calls.write_text(json.dumps(history))
            report = runner(*args, **kwargs)
            if action == 'crash':
                os._exit(23)
            return report
        ports.it.runner = durable_runner
        packet_file = root / 'packet.json'
        packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file),
                                        '--state', str(root / 'entry.sqlite')], pair_ports=ports)
        result = json.loads(output.getvalue())
        previous.write_text(json.dumps(result))
        print(json.dumps(dict(code=code, result=result, model_calls=len(ports.http_calls),
                             runner_calls=json.loads(calls.read_text()) if calls.exists() else [],
                             effects=remote.effects)))


@pytest.mark.parametrize('action, now, expected', [('wait', 5499.999, 'waiting_it'),
    ('wait', 5500, 'stopped'), ('reboot', 101, 'stopped'), ('approve', 3699.999, 'it_passed'),
    ('approve', 3700, 'stopped'), ('crash', 101, 'stopped'), ('crash-correct', 101, 'stopped')])
def test_cli_waiting_and_unknown_it_survive_a_new_process(tmp_path, action, now, expected):
    import json
    import subprocess
    import sys
    command = [sys.executable, '-B', '-c',
        'from test_orbita_pair_it import process_worker; from pathlib import Path; import sys; '
        'process_worker(Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]))', str(tmp_path)]
    def invoke(action, now):
        return subprocess.run(command + [action, str(now)], capture_output=True, text=True, timeout=90)
    first = invoke('wait', 100)
    assert first.returncode == 0, first.stderr + first.stdout
    assert json.loads(first.stdout)['result']['status'] == 'waiting_it'
    resumed = invoke('crash' if action == 'crash-correct' else action, now)
    if action in ('crash', 'crash-correct'):
        assert resumed.returncode == 23, resumed.stderr + resumed.stdout
        resumed = invoke('correct-after-crash' if action == 'crash-correct' else 'resume', now)
    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    report = json.loads(resumed.stdout)
    assert report['result']['status'] == expected, report
    assert report['model_calls'] == 0 and report['effects'] == ['claim']
    if action in ('crash', 'crash-correct'):
        assert report['result']['reason'] == 'queue_it_outcome_unknown', report
        assert report['runner_calls'] == ['it']
    else:
        assert len(report['runner_calls']) == (2 if expected == 'it_passed' else 0)
