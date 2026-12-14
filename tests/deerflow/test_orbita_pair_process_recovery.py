"""Restart the production CLI with independent durable synthetic services."""
import json
import subprocess
import sys
import os
import tempfile

import pytest


def run_worker(root, fault='', phase='after', now=100, domain='pair-test'):
    script = ('from pathlib import Path; from pair_restart_worker import worker; '
              'import sys; worker(Path(sys.argv[1]), sys.argv[2], sys.argv[3], '
              'float(sys.argv[4]), sys.argv[5])')
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        process = subprocess.run([sys.executable, '-B', '-c', script, str(root), fault, phase, str(now), domain],
                                 env=os.environ | {'TMPDIR': temporary}, capture_output=True, text=True, timeout=120)
    assert process.returncode in (0, 19), process.stderr[-4000:] + process.stdout[-3000:]
    return process.returncode, json.loads(process.stdout.splitlines()[-1]) if process.returncode == 0 else None


@pytest.mark.parametrize('effect', ['claim', 'pr', 'merge', 'comment', 'close', 'dispatch'])
@pytest.mark.parametrize('phase', ['before', 'after'])
def test_full_pair_resumes_without_repeating_effects(tmp_path, effect, phase):
    assert run_worker(tmp_path, effect, phase)[0] == 19
    code, report = run_worker(tmp_path)
    assert code == 0
    if phase == 'after':
        assert report['result']['status'] == 'completed', report
        assert report['effects'] == [['claim', 'comment', 'close'], ['claim', 'comment', 'close']]
        assert report['publication'] == ['ref', 'pr', 'ready', 'merge']
        assert report['requests'] == dict(claim=2, pr=1, merge=1, comment=2, close=2, dispatch=1, it=4)
    else:
        assert report['result']['status'] in ('stopped', 'claim_unconfirmed'), report
        assert report['requests'][effect] == 1, report
        assert report['effects'][1] == []
    _, repeated = run_worker(tmp_path)
    assert repeated == report


def test_supervisor_stop_overrides_completed_pair_after_restart(tmp_path):
    _, completed = run_worker(tmp_path)
    assert completed['result']['status'] == 'completed'
    _, stopped = run_worker(tmp_path, 'supervisor')
    assert stopped['result']['status'] == 'stopped', stopped['result']['status']
    assert stopped['result']['reason'] == 'pilot_deadline_exceeded'
    assert stopped['requests'] == completed['requests']
    assert stopped['effects'] == completed['effects']
    _, repeated = run_worker(tmp_path)
    assert repeated == stopped


def test_supervisor_preserves_unknown_it_even_with_fresh_grant(tmp_path):
    assert run_worker(tmp_path, 'it')[0] == 19
    _, stopped = run_worker(tmp_path, 'supervisor')
    assert stopped['result']['reason'] == 'pilot_deadline_exceeded'
    first = stopped['result']['pair']['results'][0]
    assert first['it']['stages'] == [dict(stage='targeted', status='unknown')]
    assert stopped['result']['pair']['audit']['tasks'][0]['it_grant']['expires_at'] == 3700
    assert stopped['requests'] == dict(claim=1, it=1)
    assert run_worker(tmp_path, 'fresh-grant', now=200)[1] == stopped


def test_ci_rollback_cannot_increase_audited_remaining_time(tmp_path):
    assert run_worker(tmp_path, 'rollback')[0] == 19
    _, stopped = run_worker(tmp_path, now=150)
    assert stopped['result']['reason'] == 'pilot_clock_unconfirmed'
    assert stopped['result']['pair']['audit']['tasks'][0]['ci_remaining_seconds'] is None


def test_report_retains_grants_role_receipts_and_original_budgets(tmp_path):
    _, report = run_worker(tmp_path)
    assert report['result']['status'] == 'completed'
    audit = report['result']['pair']['audit']
    assert audit['repository'] == 'prmAim/orbita'
    assert audit['observed_at'] == 100 and audit['clock'] == 'pair-test'
    assert audit['pair_remaining_seconds'] == 10800
    for number, task in zip((20, 21), audit['tasks'], strict=True):
        assert task['issue'] == number and task['node_id'] == f'issue-{number}'
        assert task['status'] == 'completed' and task['head'] and task['tree']
        assert task['remaining_seconds'] == 5400 and task['ci_remaining_seconds'] == 1800
        assert task['it_grant']['issued_at'] == 100 and task['it_grant']['expires_at'] == 3700
        assert task['it_grant']['binding'] == task['it_binding']
        assert task['roles']['plan']['skill_digest'] and task['roles']['implement']['context_digest']
        assert task['roles']['review-result']['receipt_digest']
        assert task['main_ci'] and task['closeout']['complete'] is True
        assert 'body' not in task['closeout']['readback']
        assert task['implementations_used'] == 1 and task['implementations_remaining'] == 2
    serialized = json.dumps(audit)
    assert 'fixture-token' not in serialized and 'fixture-refresh' not in serialized
    assert 'class Changed' not in serialized and 'result_verification' not in serialized


@pytest.mark.parametrize('fault,now,domain', [
    ('wait', 5500, 'pair-test'), ('wait', 10900, 'pair-test'),
    ('wait', 100, 'other-boot'), ('grant-ready', 3700, 'pair-test'),
    ('pr', 1900, 'pair-test'), ('it', 100, 'pair-test'),
])
def test_restart_refuses_expired_windows_and_unknown_it_without_new_requests(tmp_path, fault, now, domain):
    run_worker(tmp_path, fault)
    before = json.loads((tmp_path / 'services.json').read_text())
    _, stopped = run_worker(tmp_path, now=now, domain=domain)
    assert stopped['result']['status'] == 'stopped', stopped
    assert stopped['requests'] == before['requests']
    if fault == 'it':
        assert stopped['result']['reason'] == 'queue_it_outcome_unknown'
        assert stopped['result']['pair']['results'][0]['it']['stages'][0]['status'] == 'unknown'
    _, repeated = run_worker(tmp_path, now=now, domain=domain)
    assert repeated == stopped


def test_confirmed_first_is_read_after_its_deadline_while_second_keeps_own_window(tmp_path):
    _, waiting = run_worker(tmp_path, 'wait21')
    assert waiting['result']['status'] == 'waiting_it', waiting
    assert [w['interval']['start'] for w in waiting['result']['pair']['windows']] == [100, 5000]
    _, completed = run_worker(tmp_path, now=5600)
    assert completed['result']['status'] == 'completed', completed
    assert completed['requests'] == dict(claim=2, pr=1, merge=1, comment=2, close=2, dispatch=1, it=4)
    audit = completed['result']['pair']['audit']
    assert [r['remaining_seconds'] for r in audit['tasks']] == [0, 4800]
    assert audit['pair_remaining_seconds'] == 5300


def test_second_is_bounded_by_pair_even_with_own_time_left(tmp_path):
    _, waiting = run_worker(tmp_path, 'late21')
    assert waiting['result']['status'] == 'waiting_it'
    _, last = run_worker(tmp_path, 'wait', now=10899)
    assert last['result']['pair']['audit']['pair_remaining_seconds'] == 1
    _, stopped = run_worker(tmp_path, now=10900)
    assert stopped['result']['reason'] == 'queue_launch_permission_expired'
    audit = stopped['result']['pair']['audit']
    assert audit['pair_remaining_seconds'] == 0 and audit['tasks'][1]['remaining_seconds'] == 500
    assert stopped['requests'] == last['requests'] == waiting['requests']


def test_corrupt_admission_binding_stops_before_resuming_it(tmp_path):
    _, waiting = run_worker(tmp_path, 'wait')
    _, stopped = run_worker(tmp_path, 'binding')
    assert stopped['result']['status'] == 'stopped'
    assert stopped['requests'] == waiting['requests'] == {'claim': 1}
    _, repeated = run_worker(tmp_path)
    assert repeated == stopped


def test_new_policy_does_not_extend_legacy_journal(tmp_path):
    _, stopped = run_worker(tmp_path, 'legacy')
    assert stopped['result']['status'] == 'stopped'
    assert stopped['requests'] == {}
    assert stopped['result']['pair']['pair_window']['start'] == 100
    assert stopped['result']['pair']['audit']['pair_remaining_seconds'] is None
    assert stopped['result']['pair']['audit']['tasks'][0]['remaining_seconds'] is None
    _, repeated = run_worker(tmp_path)
    assert repeated == stopped
