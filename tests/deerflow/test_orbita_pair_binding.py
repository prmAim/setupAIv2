"""Trusted candidate inputs remain tied to the admitted base and task."""
from test_orbita_pair_candidate import pair_fixture
from tools.orbita_pair_admission import launch_task as launch_pair
import pytest


def test_goal_revision_cannot_disagree_with_admitted_base(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    ports.candidate['goal']['revision'] = 'f' * 40
    result = launch_pair(packet, tmp_path / 'entry.sqlite', ports=ports)
    assert result['status'] == 'stopped'
    assert ports.http_calls == remote.effects == runners == []


@pytest.mark.parametrize('plan', ['[]', 'null', 'broken json'])
def test_malformed_plan_has_durable_sanitized_reason(tmp_path, monkeypatch, plan):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    ports.plan_text = plan
    state = tmp_path / 'entry.sqlite'
    result = launch_pair(packet, state, ports=ports)
    assert result['reason'] == 'criteria_plan_incomplete', result
    assert launch_pair(packet, state, ports=ports) == result
    assert len(ports.http_calls) == 1 and observed == runners == []
