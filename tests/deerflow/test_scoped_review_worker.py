"""Offline worker integration. Optional real sealed input is mounted read-only under /review-input."""
import json
import time
import os
from pathlib import Path

import httpx
import pytest

from test_managed_codex import home, event
from tools import orbita_review_worker as worker
from tools.cycle_recovery import Recovery, fingerprint
from tools.deerflow_skills import bundle_digest
from tools.orbita_pilot_worker import PilotStop


@pytest.fixture
def package(tmp_path, monkeypatch):
    if 'SETUPAIV2_REVIEW_REVISION' not in os.environ:
        monkeypatch.setenv('SETUPAIV2_REVIEW_REVISION','b'*40)
    root = Path('/review-input')
    if not root.exists():
        root = tmp_path/'review-input'
        root.mkdir()
        ctx = dict(repository='prmAim/orbita', pr=65, head='9d9a2a5e463dadacea04c57231fa346629ce7533',
                   phase='review-published', criteria=['synthetic review'])
        history, runner = {'claim_id':7402891614}, {'fixture':True}
        spec = dict(run='a'*32, context_digest=fingerprint(ctx), history_digest=fingerprint(history),
                    runner_digest=fingerprint(runner), skills_bundle=bundle_digest(Path('/bundle')))
        monkeypatch.setattr(worker, 'INPUT_DIGEST', fingerprint(spec))
        monkeypatch.setattr(worker, 'CONTEXT_DIGEST', fingerprint(ctx))
        for name, value in [('context',ctx), ('snapshot',spec), ('history',history), ('runner',runner),
                            ('approval',dict(authorized=False, packet=fingerprint(spec),run=spec['run']))]:
            (root/(name+'.json')).write_text(json.dumps(value))
    return root


def test_bound_review_worker(package, home, tmp_path, monkeypatch):
    from tools.orbita_review_provider import ScopedReviewRole, check_review_turn
    from setupaiv2_deerflow.codex import CodexStopped
    spec, ctx = worker.load_input(package)
    state = tmp_path/'state'
    state.mkdir()
    grant = tmp_path/'fixture-grant.json'
    start = int(time.time())
    active = dict(authorized=True, action='review-published', packet=worker.INPUT_DIGEST,
                  start=start, expires=start+3600, worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])
    calls = []
    async def respond(client, request, **kwargs):
        assert str(request.url) == 'https://chatgpt.com/backend-api/codex/responses'
        calls.append(request.url.path)
        verdict = json.dumps(dict(approved=True, head=ctx['head'], findings=[]))
        message = dict(type='message', content=[dict(type='output_text', text=verdict)])
        return httpx.Response(200, request=request, headers={'content-type':'text/event-stream'},
                              text='data: '+json.dumps(event([message]))+'\n\n')
    monkeypatch.setattr(httpx.AsyncClient, 'send', respond)
    def invoke():
        return worker.run_review(package, grant, state, Path('/bundle'))
    with pytest.raises(PermissionError):
        invoke()
    assert not list(state.iterdir())
    grant.write_text(json.dumps(active))
    role = ScopedReviewRole(Path('/bundle'), grant, fingerprint(active))
    for phase, target in [('implement',ctx), ('review-published',ctx|dict(pr=66)),
                          ('review-published',ctx|dict(head='0'*40))]:
        with pytest.raises(PermissionError):
            role.execute(phase, 'code-review', target, [])
    with pytest.raises(CodexStopped):
        check_review_turn()
    assert not calls
    receipt = invoke()
    assert receipt['approved'] and receipt['head']==ctx['head'] and receipt['binding']==fingerprint(ctx)
    grant.write_text(json.dumps(active | dict(start=start-1, expires=start+3599)))
    assert invoke()==receipt
    grant.unlink()
    assert worker.readback(package,state)==dict(status='recorded', authorized=False, receipt=receipt)
    assert len(calls)==1


def test_revocation_between_model_checks(package, home, tmp_path, monkeypatch):
    from setupaiv2_deerflow import codex
    spec, ctx = worker.load_input(package)
    state=tmp_path/'state'
    state.mkdir()
    grant=tmp_path/'fixture-grant.json'
    start=int(time.time())
    grant.write_text(json.dumps(dict(authorized=True,action='review-published',packet=worker.INPUT_DIGEST,
                                     start=start,expires=start+3600,worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])))
    original=codex.fresh_credential
    refreshes=[]
    async def revoke():
        value=await original()
        refreshes.append(1)
        grant.write_text('{}')
        return value
    monkeypatch.setattr(codex,'fresh_credential',revoke)
    requests=[]
    async def forbidden(*args,**kwargs):
        requests.append(1)
        raise AssertionError('revoked grant reached HTTP')
    monkeypatch.setattr(httpx.AsyncClient,'send',forbidden)
    with pytest.raises(PilotStop,match='^orbita_model_permission_missing$'):
        worker.run_review(package,grant,state,Path('/bundle'))
    assert len(refreshes)==1 and requests==[]
    assert Recovery(state/'exact-review.sqlite').progress(spec['run']+':published-review')['reason']=='orbita_model_permission_missing'

def test_unopenable_ledger_stops_before_loading_role(package, tmp_path, monkeypatch):
    now=int(time.time())
    grant=tmp_path/'fixture-grant.json'
    grant.write_text(json.dumps(dict(authorized=True,action='review-published',packet=worker.INPUT_DIGEST,
                                     start=now,expires=now+3600,worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])))
    with pytest.raises(worker.PayloadLedgerUnavailable):
        worker.run_review(package,grant,tmp_path/'missing',Path('/bundle'))
