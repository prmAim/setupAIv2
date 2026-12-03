"""Exercise the operator worker with a real local child and a durable recovery database."""
import sys
from unittest.mock import Mock, patch
import subprocess

import pytest

from tools import orbita_pilot_worker as worker
from tools.cycle_recovery import Recovery


def test_blocked_worker_is_killed_and_restart_cannot_buy_more_time(tmp_path, monkeypatch):
    db = tmp_path / 'progress.sqlite'
    run = 'a' * 32
    path = tmp_path / 'started'
    window = worker.PilotWindow(Recovery(db), run)
    monkeypatch.setattr(worker, 'RUN_SECONDS', 1)
    command = [sys.executable, '-c',
               'import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)', str(path)]
    children = []
    start_process = subprocess.Popen
    def launch(*args, **kwargs):
        child = start_process(*args, **kwargs)
        children.append(child)
        return child

    try:
        with patch.object(worker.subprocess, 'Popen', side_effect=launch), pytest.raises(
                worker.PilotStop, match='pilot_deadline_exceeded'):
            worker.supervise(window, command)
        assert children[0].returncode is not None and children[0].returncode < 0
    finally:
        for child in children:
            child.kill()
            child.wait()
    assert path.exists()
    start = window.recovery.progress(window.key)
    reopened = worker.PilotWindow(Recovery(db), run)
    with pytest.raises(worker.PilotStop, match='pilot_deadline_exceeded'):
        worker.supervise(reopened, ['this-command-must-never-start'])
    assert reopened.recovery.progress(window.key) == start


@pytest.mark.parametrize('elapsed,expected', [(0, 1800), (3200, 400)])
def test_ci_wait_is_inside_pilot_window(tmp_path, monkeypatch, elapsed, expected):
    db = tmp_path / 'progress.sqlite'
    tick = [1000]
    monkeypatch.setattr(worker, '_now', lambda: tick[0])
    window = worker.PilotWindow(Recovery(db), 'c' * 32)
    window.start()
    tick[0] += elapsed
    ci = Mock()
    ci.observe.return_value = dict(status='waiting')
    assert window.observe('main', 'a' * 40, ci.observe, lambda row: row['status'] == 'success')['status'] == 'waiting'
    again = worker.PilotWindow(Recovery(db), 'c' * 32)
    assert again.remaining() == expected

    def delayed_success(*args):
        tick[0] += expected
        return dict(status='success')

    ci.observe.side_effect = delayed_success
    with pytest.raises(worker.PilotStop, match='deadline_exceeded'):
        again.observe('main', 'a' * 40, ci.observe, lambda row: row['status'] == 'success')
    assert again.recovery.progress(again.key + ':ci')['since'] is not None


def test_pr_and_main_share_one_ci_allowance(tmp_path, monkeypatch):
    tick = [100]
    monkeypatch.setattr(worker, '_now', lambda: tick[0])
    window = worker.PilotWindow(Recovery(tmp_path / 'state.sqlite'), 'a' * 32)
    window.start()
    window.observe('pr', 'first', lambda: False, bool)
    tick[0] += 1200
    window.observe('pr', 'first', lambda: True, bool)
    tick[0] += 600  # Other work consumes only the overall allowance.
    window.observe('main', 'merge', lambda: False, bool)
    assert window.remaining() == 600
    tick[0] += 600
    with pytest.raises(worker.PilotStop, match='ci_deadline_exceeded'):
        window.observe('main', 'merge', lambda: True, bool)


@pytest.mark.parametrize('stage', ['pr', 'main'])
def test_lost_write_response_does_not_defer_start_of_ci_budget(tmp_path, monkeypatch, stage):
    tick = [100]
    monkeypatch.setattr(worker, '_now', lambda: tick[0])
    db = tmp_path / 'state.sqlite'
    run = 'b' * 32
    window = worker.PilotWindow(Recovery(db), run)
    window.start()
    window.begin_ci(stage)
    tick[0] += worker.CI_SECONDS
    with pytest.raises(worker.PilotStop, match='ci_deadline_exceeded'):
        worker.PilotWindow(Recovery(db), run).observe(stage, 'sha', lambda: True, bool)
    with pytest.raises(worker.PilotStop, match='pilot_run_changed'):
        worker.PilotWindow(Recovery(db), 'a' * 32).start()

def test_runner_rejects_foreign_clock_before_docker_and_cleans_after_timeout(tmp_path, monkeypatch):
    from tools.orbita_runner import run
    window = worker.PilotWindow(Recovery(tmp_path / 'budget.sqlite'), 'a' * 32)
    window.start()
    deadline = window.runner_deadline()
    with pytest.raises(worker.PilotStop, match='clock_unconfirmed'):
        worker.RunnerDeadline('other', deadline.expires).timeout(30)
    tick = [deadline.expires - 2]
    monkeypatch.setattr(worker, '_now', lambda: tick[0])
    operations = []
    def docker(args, **kwargs):
        if 'create' in args:
            operations.append('create')
            assert 0 < kwargs['deadline'].timeout(kwargs['timeout']) <= 2
            tick[0] = deadline.expires
            return subprocess.CompletedProcess(args, 0, stdout=b'a' * 64)
        if not kwargs['cleanup']:
            kwargs['deadline'].timeout(30)
        assert 'rm' in args
        operations.append('cleanup')
        assert kwargs['timeout'] == 30 and kwargs['cleanup']
        return subprocess.CompletedProcess(args, 0, stdout=b'')
    with patch('tools.orbita_runner.broker_command', side_effect=docker):
        with pytest.raises(worker.PilotStop, match='pilot_deadline_exceeded'):
            run({'file': b'content'}, {'file': '100644'}, 'sha256:' + 'a' * 64, deadline=deadline)
    assert operations == ['create', 'cleanup']


def test_sleep_during_broker_command_kills_cli_on_next_poll(monkeypatch):
    tick = [100]
    monkeypatch.setattr(worker, '_now', lambda: tick[0])
    deadline = worker.RunnerDeadline(worker._clock_id(), 110)
    with patch.object(subprocess, 'Popen') as launch:
        child = launch.return_value.__enter__.return_value
        child.poll.return_value = None
        def suspended(timeout):
            assert 0 < timeout <= 1
            tick[0] += 60
            raise subprocess.TimeoutExpired('docker', timeout)
        child.communicate.side_effect = suspended
        with pytest.raises(worker.PilotStop, match='pilot_deadline_exceeded'):
            worker.broker_command(['docker'], timeout=180, deadline=deadline)
        child.kill.assert_called_once()
