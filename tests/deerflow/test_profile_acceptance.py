"""Acceptance runs the same public profile interface in fresh processes."""
import subprocess
import sys
import json
import os
from pathlib import Path
import pytest
from tools import verify_profile_queue
from tools.cycle_recovery import fingerprint


def scope_packet():
    return json.loads(Path(verify_profile_queue.__file__).with_name('verify_profile_queue_scopes.json').read_text())


def test_fixture_journal_reader_preserves_in_memory_effect_counts(tmp_path):
    import sqlite3
    from types import SimpleNamespace
    from tools.verify_profile_cycle import persistent_remote, read_fixture_journal

    path = tmp_path / 'remote.sqlite'
    with pytest.raises(sqlite3.OperationalError):
        read_fixture_journal(path)
    assert not path.exists()
    remote = persistent_remote(SimpleNamespace(profile=SimpleNamespace(repo='fixture/orbita')), path, 'none')
    remote.effect('claim', lambda: remote.effects.append('claim'))
    remote.effects.append('unpersisted')
    before = path.read_bytes()
    saved, requests = read_fixture_journal(path)
    assert requests == {'claim': 1} and saved['effects'] == ['claim']
    assert remote.counts() == dict(requests={'claim': 1}, effects={'claim': 1, 'unpersisted': 1})
    assert path.read_bytes() == before


@pytest.mark.parametrize('field,value', [('repository', 'other/orbita'), ('snapshot_main', 'f' * 40),
                                         ('authorized', True), ('allow_partial_handoff', True)])
def test_queue_rejects_changed_scope_binding(field, value):
    with pytest.raises(RuntimeError, match='unexpected offline scope packet'):
        verify_profile_queue.orbita_scope_digests(scope_packet() | {field: value})


def test_queue_rejects_ambiguous_issue_scope():
    packet = scope_packet()
    packet['profiles'].append(packet['profiles'][0])
    with pytest.raises(RuntimeError, match='one scope per issue'):
        verify_profile_queue.orbita_scope_digests(packet)


def test_profile_survives_process_death_after_claim_without_workspace(tmp_path):
    for crash, expected in [('claim', 81), ('none', 0)]:
        process = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_profile_cycle',
            '--worker', '--root', str(tmp_path), '--crash', crash], capture_output=True, text=True, timeout=120)
        assert process.returncode == expected, process.stderr[-4000:] + process.stdout[-2000:]


def test_two_issues_and_another_profile_use_one_controller_without_manual_handoff(tmp_path):
    from tools.orbita_operator_packet import packet_for
    from tools.verify_orbita_postgres import IMAGES
    execution = packet_for('a' * 40, 'sha256:' + 'a' * 64, '1' * 32,
                           dict.fromkeys(IMAGES, 'sha256:' + 'b' * 64))
    packet_path = tmp_path / 'packet.json'
    packet_path.write_text(json.dumps(dict(packet=execution, digest=fingerprint(execution))))
    process = subprocess.run([sys.executable, '-B', '-m', 'tools.orbita_operator', 'queue-packet', 'rehearse',
        '--root', str(tmp_path), '--packet', str(packet_path)], capture_output=True, text=True, timeout=240,
        env=os.environ | dict(SETUPAIV2_QUEUE_OPERATOR_COMMIT=execution['operator_commit'],
                              SETUPAIV2_QUEUE_RUNTIME_IMAGE=execution['runtime_image']))
    assert process.returncode == 0, process.stderr[-4000:] + process.stdout[-2000:]
    report = json.loads(process.stdout)
    assert report['completed'] == {'fixture/orbita': 2, 'fixture/fortune': 1}
    assert report['dispatches'] == 1
    first, second, _ = report['reports']
    packet = scope_packet()
    for run, scope in zip((first, second), packet['profiles'], strict=True):
        assert run['constraints'] == ['offline', fingerprint([packet['repository'], packet['snapshot_main'], scope]),
                                      fingerprint(execution)]
        assert run['execution_packet'] == fingerprint(execution)
        assert run['budget']['binding']['packet'] == fingerprint(execution)
        assert run['budget']['ci']['used'] < execution['limits']['ci_seconds_per_task']
        assert run['budget']['ci']['since'] is None
        bound = run['claim_profile']
        assert bound['profile'] == scope
        assert bound['claim']['number'] == scope['issue']
        assert bound['revision'] == run['base']
        assert bound['live_authorized'] is False
    assert first['task']['issue_number'] == 21
    assert first['counts']['20']['effects']['close'] == 1
    assert not first['counts']['21']['requests']
    assert not second['task'] and second['counts']['21']['effects']['claim'] == 1
    assert second['base'] == first['merge']
    assert second['claim_profile']['predecessor'] == first['claim_profile']['claim']['run_id']
    assert second['claim_profile']['predecessor_digest']


@pytest.mark.parametrize('lost_report,expired', [
    (False, None), (True, None), (False, 'pair'), (True, 'pair'), (False, 'task'),
])
def test_queue_resumes_after_completed_predecessor_window_expires(tmp_path, monkeypatch, capsys,
                                                                 lost_report, expired):
    from contextlib import closing
    import sqlite3
    from tools.cycle_recovery import Recovery
    from tools.orbita_operator_packet import packet_for
    from tools.orbita_queue_window import QueueWindow
    from tools.orbita_pilot_worker import PilotStop
    from tools import orbita_pilot_worker as pilot
    from tools.verify_orbita_postgres import IMAGES

    packet = packet_for('a' * 40, 'sha256:' + 'a' * 64, '1' * 32,
                        dict.fromkeys(IMAGES, 'sha256:' + 'b' * 64))
    packet_path = tmp_path / 'packet.json'
    packet_path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    first_run = packet['tasks'][0]['run']
    # The first process finishes, but its stdout never reaches the supervisor.
    process = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_profile_queue', '--worker',
        '--root', str(tmp_path / 'orbita'), '--repository', 'fixture/orbita', '--run', first_run,
        '--packet', str(packet_path)], capture_output=True, text=True, timeout=120)
    assert process.returncode == 0, process.stderr[-4000:]
    recovery = Recovery(tmp_path / 'orbita/controller.sqlite')
    if lost_report:
        # Also cover interruption between completion and report persistence,
        # including finish_cycle returning before the profile's final save.
        with closing(sqlite3.connect(recovery.path)) as db, db:
            db.execute('DELETE FROM progress WHERE run=?', ('queue-report:' + first_run,))
        saved = recovery.progress('profile:' + first_run)
        saved.pop('completion')
        recovery.progress('profile:' + first_run, saved)
    second_run = fingerprint([first_run, 'fixture/orbita', 21])[:32]
    second_window = QueueWindow(recovery, packet, second_run, repository='fixture/orbita')
    second_window.start()
    second_interval = recovery.progress(second_window.task.key)
    # Simulate expiry only for the completed task. This does not depend on
    # the CI host having already been booted for more than an hour.
    remaining = pilot.PilotWindow.remaining
    def task_remaining(window):
        if window.key == 'orbita-window:' + first_run:
            raise PilotStop('pilot_deadline_exceeded')
        return remaining(window)
    monkeypatch.setattr(pilot.PilotWindow, 'remaining', task_remaining)
    queue_key = 'queue-window:' + first_run
    if expired:
        now = pilot._now()
        monkeypatch.setattr(pilot, '_now', lambda: now + (7300 if expired == 'pair' else 3601))
        monkeypatch.setattr(subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('expired worker launched'))
    launched = []
    supervise = QueueWindow.supervise
    def supervise_remaining(window, command):
        assert window.run != first_run, 'completed predecessor must not run again'
        launched.append(window.run)
        return supervise(window, command)
    monkeypatch.setattr(QueueWindow, 'supervise', supervise_remaining)
    argv = ['--root', str(tmp_path), '--packet', str(packet_path)]
    if expired:
        reason = 'queue_deadline_exceeded' if expired == 'pair' else 'pilot_deadline_exceeded'
        with pytest.raises(PilotStop, match=reason):
            verify_profile_queue.main(argv)
        assert recovery.progress(queue_key + ':stop')['reason'] == reason
        return
    verify_profile_queue.main(argv)
    report = json.loads(capsys.readouterr().out)
    assert len(launched) == 1
    assert report['completed'] == {'fixture/orbita': 2, 'fixture/fortune': 1}
    assert report['dispatches'] == 1
    first, second, _ = report['reports']
    assert first['counts']['20']['effects'] == second['counts']['20']['effects']
    assert first['counts']['20']['effects']['dispatch'] == 1
    assert second['counts']['21']['effects']['claim'] == 1
    assert second['base'] == first['merge']
    assert recovery.progress(second_window.task.key) == second_interval
    assert recovery.progress(queue_key + ':stop') is None
    # Completed pair readback needs no new worker, even after its windows expire.
    monkeypatch.setattr(QueueWindow, 'supervise', lambda *args: pytest.fail('unexpected worker'))
    verify_profile_queue.main(argv)
    assert json.loads(capsys.readouterr().out) == report
    with pytest.raises(RuntimeError, match='queue report binding changed'):
        verify_profile_queue.read_report(recovery, 'fixture/orbita', first_run,
                                         packet | dict(operator_commit='c' * 40))
    completion = recovery.progress(first_run)
    completion['closeout']['readback']['state'] = 'open'
    recovery.progress(first_run, completion)
    with pytest.raises(RuntimeError, match='queue report completion unconfirmed'):
        verify_profile_queue.read_report(recovery, 'fixture/orbita', first_run, packet)
    completion['closeout']['readback']['state'] = 'closed'
    recovery.progress(first_run, completion)
    # A supervisor can persist expiry after the last worker wrote its report.
    # Confirmed reports must not mask that explicit, durable refusal as PASS.
    recovery.progress(queue_key + ':stop', dict(run=second_run, reason='queue_deadline_exceeded'))
    before = recovery.path.read_bytes()
    with pytest.raises(PilotStop, match='queue_deadline_exceeded'):
        verify_profile_queue.main(argv)
    assert capsys.readouterr().out == ''
    assert recovery.path.read_bytes() == before
