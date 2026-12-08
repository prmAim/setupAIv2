"""Recovery through the public packet launcher in distinct isolated processes."""
import json
import os
import subprocess
import sys
import pytest

from tools.cycle_recovery import fingerprint
from tools.cycle_recovery import Recovery
from tools.orbita_operator_packet import packet_for
from tools.verify_orbita_postgres import IMAGES


def launch(root, *, crash='none', scenario='unchanged-unchanged', clock_advance=0):
    packet = packet_for('a' * 40, 'sha256:' + 'b' * 64, '1' * 32,
                        dict.fromkeys(IMAGES, 'sha256:' + 'c' * 64))
    path = root / 'packet.json'
    path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    env = {key: os.environ[key] for key in ('PATH', 'PYTHONPATH', 'DEER_FLOW_HOME', 'HOME', 'TMPDIR')
           if key in os.environ}
    env.update(SETUPAIV2_QUEUE_OPERATOR_COMMIT=packet['operator_commit'],
               SETUPAIV2_QUEUE_RUNTIME_IMAGE=packet['runtime_image'])
    entry = ['-m', 'tools.orbita_operator']
    if clock_advance:
        entry = ['-c', 'import sys; from tools import orbita_pilot_worker as p; '
                 f'original=p._now; p._now=lambda: original()+{clock_advance!r}; '
                 'from tools.orbita_operator import main; sys.exit(main())']
    return subprocess.run([sys.executable, '-B', *entry, 'queue-packet',
        'rehearse-pair', '--packet', str(path), '--root', str(root / 'state'),
        '--scenario', scenario, '--crash', crash], env=env, text=True, capture_output=True, timeout=180)


@pytest.mark.parametrize('scenario', ['unchanged-unchanged', 'merge-unchanged'])
def test_pair_recovers_confirmed_handoff_in_new_process(tmp_path, scenario):
    interrupted = launch(tmp_path, crash='handoff', scenario=scenario)
    assert interrupted.returncode == 81, interrupted.stdout + interrupted.stderr
    resumed = launch(tmp_path, scenario=scenario)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    report = json.loads(resumed.stdout)
    assert report['result']['status'] == 'completed'
    first = {'claim': 1, 'comment': 1, 'close': 1, 'dispatch': 1}
    if scenario.startswith('merge-'):
        first.update(ref=1, pr=1, merge=1)
    assert report['counts'] == {'20': first,
                                '21': {'claim': 1, 'comment': 1, 'close': 1}}
    assert report['live_calls'] == 0 and report['authorized'] is False


def test_completed_first_is_read_after_its_task_deadline(tmp_path):
    interrupted = launch(tmp_path, crash='handoff')
    assert interrupted.returncode == 81, interrupted.stdout + interrupted.stderr
    journal = Recovery(tmp_path / 'state/orbita/pair/queue/controller.sqlite')
    key = 'orbita-window:' + '1' * 32
    interval = journal.progress(key)
    resumed = launch(tmp_path, clock_advance=3601)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert json.loads(resumed.stdout)['result']['status'] == 'completed'
    assert journal.progress(key) == interval


def test_durable_supervisor_stop_overrides_cached_pair_report(tmp_path):
    complete = launch(tmp_path)
    assert complete.returncode == 0, complete.stdout + complete.stderr
    journal = Recovery(tmp_path / 'state/orbita/pair/queue/controller.sqlite')
    journal.initial_progress('queue-window:' + '1' * 32 + ':stop',
                             dict(run='1' * 32, reason='pilot_deadline_exceeded'))
    for _ in range(2):
        result = launch(tmp_path)
        assert result.returncode == 1, result.stdout[:500] + result.stderr[-1000:]
        assert json.loads(result.stdout)['reason'] == 'pilot_deadline_exceeded'


@pytest.mark.parametrize('crash,scenario', [
    (crash, 'unchanged-unchanged') for crash in ('claim', 'comment', 'close', 'dispatch', 'closeout')
] + [(crash, 'merge-unchanged') for crash in ('pr', 'closeout', 'dispatch')])
def test_confirmed_effects_survive_process_loss(tmp_path, crash, scenario):
    interrupted = launch(tmp_path, crash=crash, scenario=scenario)
    assert interrupted.returncode == 81, interrupted.stdout[:500] + interrupted.stderr[-1000:]
    resumed = launch(tmp_path, scenario=scenario)
    assert resumed.returncode == 0, resumed.stdout[:500] + resumed.stderr[-1000:]
    report = json.loads(resumed.stdout)
    assert report['result']['status'] == 'completed'
    assert all(count == 1 for counts in report['counts'].values() for count in counts.values())
    assert report['counts']['20']['dispatch'] == 1
    assert report['counts']['21']['claim'] == 1


def test_second_recovers_own_publication_without_restarting_first(tmp_path):
    interrupted = launch(tmp_path, crash='second-pr', scenario='merge-merge')
    assert interrupted.returncode == 81, interrupted.stdout[:500] + interrupted.stderr[-1000:]
    resumed = launch(tmp_path, scenario='merge-merge')
    assert resumed.returncode == 0, resumed.stdout[:500] + resumed.stderr[-1000:]
    report = json.loads(resumed.stdout)
    assert report['result']['status'] == 'completed'
    assert report['counts'] == report['requests']
    assert report['counts']['20']['dispatch'] == 1
    assert all(count == 1 for counts in report['counts'].values() for count in counts.values())


def test_unknown_claim_stays_stopped_across_processes(tmp_path):
    from tools.verify_profile_cycle import read_fixture_journal
    interrupted = launch(tmp_path, crash='claim-intent')
    assert interrupted.returncode == 81, interrupted.stderr[-1000:]
    reasons = []
    for _ in range(2):
        resumed = launch(tmp_path)
        assert resumed.returncode == 1, resumed.stdout[:500] + resumed.stderr[-1000:]
        reasons.append(json.loads(resumed.stdout)['reason'])
    assert reasons == ['claim_unconfirmed', 'claim_unconfirmed']
    _, requests = read_fixture_journal(tmp_path / 'state/orbita/pair/issue-20.sqlite')
    assert requests == {}


@pytest.mark.parametrize('damage', ['database', 'profile-missing', 'claim', 'base', 'claim-marker'])
def test_lost_or_changed_recovery_binding_is_durably_rejected(tmp_path, damage):
    from contextlib import closing
    import sqlite3
    interrupted = launch(tmp_path, crash='handoff')
    assert interrupted.returncode == 81, interrupted.stderr[-1000:]
    path = tmp_path / 'state/orbita/pair/queue/controller.sqlite'
    journal = Recovery(path)
    if damage == 'database':
        path.unlink()
    elif damage == 'claim-marker':
        marker, = (path.parent / 'claims').glob('20.*')
        marker.unlink()
    elif damage == 'profile-missing':
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DELETE FROM progress WHERE run=?', ('queue-profile:' + '1' * 32,))
    else:
        key = 'profile:' + '1' * 32
        saved = journal.progress(key)
        if damage == 'claim':
            saved['claim']['claim_id'] = 999
        else:
            saved['binding']['revision'] = 'f' * 40
        journal.progress(key, saved)
    for _ in range(2):
        resumed = launch(tmp_path)
        assert resumed.returncode == 1, resumed.stdout[:500] + resumed.stderr[-1000:]
        assert json.loads(resumed.stdout)['status'] == 'stopped'


@pytest.mark.parametrize('damage,reason', [('pair-expired', 'queue_deadline_exceeded'),
                                         ('clock', 'pilot_clock_unconfirmed')])
def test_restart_preserves_pair_window_and_clock_domain(tmp_path, damage, reason):
    interrupted = launch(tmp_path, crash='handoff')
    assert interrupted.returncode == 81, interrupted.stderr[-1000:]
    journal = Recovery(tmp_path / 'state/orbita/pair/queue/controller.sqlite')
    key = 'queue-window:' + '1' * 32
    interval = journal.progress(key)
    if damage == 'clock':
        interval['boot'] = 'different-clock-domain'
        journal.progress(key, interval)
    for _ in range(2):
        resumed = launch(tmp_path, clock_advance=7201 if damage == 'pair-expired' else 0)
        assert resumed.returncode == 1, resumed.stdout[:500] + resumed.stderr[-1000:]
        assert json.loads(resumed.stdout)['reason'] == reason
    assert journal.progress(key) == interval


def test_unchanged_completion_obeys_shared_ci_budget(tmp_path, monkeypatch):
    from dataclasses import replace
    from test_orbita_queue_pair import pair_fixture
    from tools import orbita_pilot_worker as pilot
    from tools.orbita_operator_adapters import execute_pair
    tick = [100.0]
    monkeypatch.setattr(pilot, '_now', lambda: tick[0])
    cycle, _, first, second, build = pair_fixture(tmp_path, monkeypatch,
        first_unchanged=True, second_unchanged=True)
    ci = cycle.project.ci
    class SlowCI:
        binding, repository = ci.binding, ci.repository
        def observe(self, sha, base):
            tick[0] += 1800
            return ci.observe(sha, base)
    cycle.project = replace(cycle.project, ci=SlowCI())
    result = execute_pair(cycle, build)
    assert (result['status'], result['reason']) == ('stopped', 'ci_deadline_exceeded')
    assert first.effects == ['claim'] and second.effects == []
