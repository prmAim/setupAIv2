"""Trusted candidate inputs remain tied to the admitted base and task."""
from test_orbita_pair_candidate import pair_fixture
from tools.orbita_pair_admission import launch_pair


def test_goal_revision_cannot_disagree_with_admitted_base(tmp_path, monkeypatch):
    packet, ports, remote, observed, runners, _ = pair_fixture(tmp_path, monkeypatch)
    ports.candidate['goal']['revision'] = 'f' * 40
    result = launch_pair(packet, tmp_path / 'entry.sqlite', ports=ports)
    assert result['status'] == 'stopped'
    assert ports.http_calls == remote.effects == runners == []
