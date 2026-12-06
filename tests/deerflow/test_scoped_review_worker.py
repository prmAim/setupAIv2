"""Offline worker integration. Optional real sealed input is mounted read-only under /review-input."""
import json
import time
import os
from pathlib import Path

import httpx
import pytest

from test_managed_codex import home, event, write_auth
from tools import orbita_review_worker as worker
from tools.cycle_recovery import Recovery, canonical, fingerprint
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
        ctx = dict(repository='prmAim/orbita', pr=65, head='c20cb72869b002a8d3fe26653124cab73462a56c',
                   phase='review-published', criteria=['synthetic review'], previous_attempt={'reason':'published_review_response_invalid'},
                   rerun_evidence=dict(previous_findings=['fixture finding'], issue_64_criteria=['fixture criterion'],
                                       offline_cli_runs=[dict(trace=['17', '29', '29'], exit_code=0),
                                                         dict(trace=['17', '29', '17', '29'], exit_code=1)]))
        history, runner = {'claim_id':7402891614}, {'fixture':True}
        spec = dict(run='a'*32, context_digest=fingerprint(ctx), history_digest=fingerprint(history),
                    runner_digest=fingerprint(runner), skills_bundle=bundle_digest(Path('/bundle')))
        monkeypatch.setattr(worker, 'INPUT_DIGEST', fingerprint(spec))
        monkeypatch.setattr(worker, 'CONTEXT_DIGEST', fingerprint(ctx))
        for name, value in [('context',ctx), ('snapshot',spec), ('history',history), ('runner',runner),
                            ('approval',dict(authorized=False, packet=fingerprint(spec),run=spec['run']))]:
            (root/(name+'.json')).write_text(json.dumps(value))
    return root


@pytest.mark.parametrize('old_packet', [False, True], ids=['substituted-head', 'previous-packet'])
def test_stale_input_stops_before_grant_or_ledger(package, tmp_path, old_packet):
    import shutil
    previous = Path('/previous-review-input')
    if old_packet and previous.is_dir():
        root = previous
    else:
        root = tmp_path/'stale-input'
        root.mkdir()
        for source in package.iterdir():
            shutil.copyfile(source, root/source.name)
        ctx = worker.read_object(root/'context.json')
        if old_packet:
            del ctx['previous_attempt']  # Previous review was for the same head.
        else:
            ctx['head'] = '245bb54b27dd14002ea1e9c1015f10bab236cfd9'
        (root/'context.json').write_text(json.dumps(ctx))
        if old_packet:
            # In portable CI build an internally consistent prior packet.
            spec = worker.read_object(root/'snapshot.json')
            spec['context_digest'] = fingerprint(ctx)
            (root/'snapshot.json').write_text(json.dumps(spec))
            (root/'approval.json').write_text(json.dumps(dict(
                authorized=False, run=spec['run'], packet=fingerprint(spec))))
    state = tmp_path/'state'
    state.mkdir()
    with pytest.raises(ValueError, match='^review_package_changed$'):
        worker.run_review(root, tmp_path/'missing-grant', state, Path('/bundle'))
    assert not list(state.iterdir())


@pytest.mark.parametrize('approved, findings', [
    (True, []),
    (False, ['fixture: missing check', {'path': 'fixture.py', 'line': 12, 'detail': 'check the retry'}]),
    (False, []),
])
def test_bound_review_worker(package, home, tmp_path, monkeypatch, approved, findings):
    from tools.orbita_review_provider import ScopedReviewRole, check_review_turn
    from setupaiv2_deerflow.codex import CodexStopped
    spec, ctx = worker.load_input(package)
    state = tmp_path/'state'
    state.mkdir()
    grant = tmp_path/'fixture-grant.json'
    write_auth(home, expires=time.time()+7200)
    start = int(time.time())
    active = dict(authorized=True, action='review-published', packet=worker.INPUT_DIGEST,
                  start=start, expires=start+3600, worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])
    calls = []
    async def respond(client, request, **kwargs):
        assert str(request.url) == 'https://chatgpt.com/backend-api/codex/responses'
        user_messages = [item['content'] for item in json.loads(request.content)['input'] if item.get('role') == 'user']
        assert any(canonical(ctx['rerun_evidence']) in message and ('For the final JSON verdict copy this exact head value: ' + ctx['head']) in message for message in user_messages)
        assert 'exactly one JSON object' in json.loads(request.content)['instructions']
        calls.append(request.url.path)
        verdict = json.dumps(dict(approved=approved, head=ctx['head'], findings=findings))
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
    if approved:
        receipt = invoke()
        grant.write_text(json.dumps(active | dict(start=start-1, expires=start+3599)))
        assert invoke()==receipt
    else:
        for _ in range(2):
            with pytest.raises(PilotStop, match='^published_review_not_approved$'):
                invoke()
    grant.unlink()
    result = worker.readback(package,state)
    assert result['status']=='recorded' and result['authorized'] is False
    assert result['receipt']==dict(approved=approved, findings=findings, head=ctx['head'],
                                   binding=fingerprint(ctx), role='review-published',
                                   skill_digest=spec['skills_bundle'])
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
    from tools import orbita_review_provider as provider
    write_auth(home, expires=time.time()+7200)
    def forbidden_refresh():
        pytest.fail('detached review entered refresh path')
    monkeypatch.setattr(codex,'fresh_credential',forbidden_refresh)
    original=provider.ReviewCodexChatModel._prepare_request
    def revoke(self,*args,**kwargs):
        result=original(self,*args,**kwargs)
        grant.write_text('{}')
        return result
    monkeypatch.setattr(provider.ReviewCodexChatModel,'_prepare_request',revoke)
    requests=[]
    async def forbidden(*args,**kwargs):
        requests.append(1)
        raise AssertionError('revoked grant reached HTTP')
    monkeypatch.setattr(httpx.AsyncClient,'send',forbidden)
    with pytest.raises(PilotStop,match='^orbita_model_permission_missing$'):
        worker.run_review(package,grant,state,Path('/bundle'))
    assert requests==[]
    assert Recovery(state/'exact-review.sqlite').progress(spec['run']+':published-review')['reason']=='orbita_model_permission_missing'

def test_unopenable_ledger_stops_before_loading_role(package, tmp_path, monkeypatch):
    now=int(time.time())
    grant=tmp_path/'fixture-grant.json'
    grant.write_text(json.dumps(dict(authorized=True,action='review-published',packet=worker.INPUT_DIGEST,
                                     start=now,expires=now+3600,worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])))
    with pytest.raises(worker.PayloadLedgerUnavailable):
        worker.run_review(package,grant,tmp_path/'missing',Path('/bundle'))

@pytest.mark.parametrize('expiry_offset, pending', [(0, False), (300, False), (1000, True)])
def test_preflight_stops_before_intent(package, home, tmp_path, expiry_offset, pending):
    start = int(time.time())
    expires = start + 3600
    write_auth(home, expires=expires+expiry_offset)
    if pending:
        (home/'refresh.pending').touch()
    grant = tmp_path/'grant.json'
    grant.write_text(json.dumps(dict(authorized=True, action='review-published', packet=worker.INPUT_DIGEST,
                                    start=start, expires=expires, worker_commit=os.environ['SETUPAIV2_REVIEW_REVISION'])))
    state = tmp_path/'state'
    state.mkdir()
    with pytest.raises(PilotStop, match='codex_(auth_window_too_short|refresh_requires_owner_recovery)'):
        worker.run_review(package, grant, state, Path('/bundle'))
    spec, _ = worker.load_input(package)
    ledger = Recovery(state/'exact-review.sqlite')
    assert ledger.progress(spec['run']+':published-review') is None
    assert not ledger.effect_reserved(spec['run']+':published-review',spec['context_digest'])
    assert (home/'refresh.pending').exists() == pending

def test_provider_error_text_is_sanitized(home, monkeypatch):
    from langchain_core.messages import HumanMessage
    from deerflow.models.openai_codex_provider import CodexChatModel
    from setupaiv2_deerflow.codex import CodexStopped
    from tools import orbita_review_provider as provider
    import asyncio
    from threading import Event
    active = Event()
    active.set()
    now = int(time.time())
    grant = dict(expires=now+3600)
    write_auth(home, expires=now+7200)
    monkeypatch.setattr(provider,'validated_grant',lambda path: grant)
    async def failed_frame(*args,**kwargs):
        raise RuntimeError('synthetic-provider-private-text')
    monkeypatch.setattr(CodexChatModel,'_agenerate',failed_frame)
    scope = provider._current_review.set((Path('/fixture'),fingerprint(grant),active))
    try:
        with pytest.raises(CodexStopped, match='^codex_request_stopped$') as error:
            asyncio.run(provider.ReviewCodexChatModel()._agenerate([HumanMessage('fixture')]))
        assert error.value.__suppress_context__
    finally:
        provider._current_review.reset(scope)


def test_readback_preserves_legacy_missing_findings(package, tmp_path):
    spec, ctx = worker.load_input(package)
    old = dict(binding=fingerprint(ctx), head=ctx['head'], approved=False,
               role='review-published', skill_digest=spec['skills_bundle'])
    Recovery(tmp_path/'exact-review.sqlite').progress(spec['run']+':published-review', old)
    assert worker.readback(package,tmp_path)==dict(status='recorded', authorized=False, receipt=old)
