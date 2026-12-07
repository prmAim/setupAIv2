"""Real native roles/controller with fixture IO; no credentials or external network."""
import json
import subprocess
import sys
from unittest.mock import patch

import pytest

from test_profile_cycle import fixture_cycle
from tools.cycle_recovery import Recovery
from tools import orbita_pilot_worker as pilot
from tools import orbita_operator_packet as packets
from tools.orbita_queue_window import QueueWindow
from tools.verify_orbita_postgres import IMAGES


def setup(tmp_path, monkeypatch):
    packet = packets.packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                                dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    cycle, fixture, remote = fixture_cycle(tmp_path)
    remote.issue['issue_number'] = 20
    goal = cycle.project.goal(None) | dict(issue_number=20)
    cycle.project.goal = lambda claim: goal
    tick = [100]
    monkeypatch.setattr(pilot, '_now', lambda: tick[0])
    window = QueueWindow(cycle.recovery, packet, packet['tasks'][0]['run'], repository='fixture/orbita')
    cycle.project.queue_window = window
    check = cycle.project.check
    cycle.project.check = lambda deadline: check()
    return cycle, fixture, remote, window, tick


def invoke(cycle, fixture, run):
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        return cycle.run(run)


def test_expired_budget_stops_before_claim_and_restart_cannot_reset_it(tmp_path, monkeypatch):
    cycle, fixture, remote, window, tick = setup(tmp_path, monkeypatch)
    window.start()
    tick[0] += 3600
    for _ in range(2):
        result = invoke(cycle, fixture, window.run)
        assert result['stop_reason'] == 'pilot_deadline_exceeded'
        assert remote.effects == []
    assert cycle.recovery.progress(window.key + ':stop')['reason'] == 'pilot_deadline_exceeded'


def test_ci_exhaustion_after_publication_prevents_merge_and_handoff(tmp_path, monkeypatch):
    cycle, fixture, remote, window, tick = setup(tmp_path, monkeypatch)
    review = cycle.project.review
    def delayed_review(expected):
        tick[0] += 1800
        return review(expected)
    cycle.project.review = delayed_review
    result = invoke(cycle, fixture, window.run)
    assert result['stop_reason'] == 'ci_deadline_exceeded'
    assert remote.effects.count('claim') == 1 and remote.effects.count('pr') == 1
    assert 'merge' not in remote.effects and 'dispatch' not in remote.effects
    effects = list(remote.effects)
    assert invoke(cycle, fixture, window.run)['stop_reason'] == 'ci_deadline_exceeded'
    assert remote.effects == effects


def test_repair_allowance_is_two_and_exhaustion_is_durable(tmp_path, monkeypatch):
    cycle, fixture, remote, window, tick = setup(tmp_path, monkeypatch)
    cycle.project.check = lambda deadline: dict(status='failure')
    result = invoke(cycle, fixture, window.run)
    assert result['stop_reason'] == 'repair_budget_exhausted'
    records = cycle.recovery.progress('engineering:' + window.run)['records']
    assert len([key for key in records if key.startswith('role:implement:')]) == 3
    assert 'pr' not in remote.effects and 'merge' not in remote.effects
    assert invoke(cycle, fixture, window.run)['stop_reason'] == 'repair_budget_exhausted'
    assert remote.effects.count('claim') == 1


def test_supervisor_kills_blocked_worker_and_preserves_expired_window(tmp_path, monkeypatch):
    monkeypatch.setitem(packets.LIMITS, 'seconds_per_task', 1)
    monkeypatch.setattr(pilot, 'RUN_SECONDS', 1)
    packet = packets.packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                                dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    recovery = Recovery(tmp_path / 'state.sqlite')
    window = QueueWindow(recovery, packet, packet['tasks'][0]['run'], repository='fixture/orbita')
    marker = tmp_path / 'started'
    command = [sys.executable, '-c',
        'import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)', str(marker)]
    children = []
    start = subprocess.Popen
    def launch(*args, **kwargs):
        process = start(*args, **kwargs)
        children.append(process)
        return process
    with patch('tools.orbita_queue_window.subprocess.Popen', side_effect=launch), \
            pytest.raises(pilot.PilotStop, match='pilot_deadline_exceeded'):
        window.supervise(command)
    assert marker.exists() and children[0].returncode < 0
    with pytest.raises(pilot.PilotStop, match='pilot_deadline_exceeded'):
        QueueWindow(recovery, packet, window.run, repository='fixture/orbita').supervise(['never-launch'])
