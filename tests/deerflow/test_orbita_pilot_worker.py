"""Exercise the operator worker with a real local child and a durable recovery database."""
import sys
from unittest.mock import Mock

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
    with pytest.raises(worker.PilotStop, match='pilot_deadline_exceeded'):
        worker.supervise(window, command)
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
