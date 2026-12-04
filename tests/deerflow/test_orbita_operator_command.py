"""Normal worker command, with synthetic GitHub, model, and runner responses."""
import base64
import asyncio
import pytest
from dataclasses import asdict
import json
from unittest.mock import AsyncMock, Mock
from pathlib import Path
from unittest.mock import patch

from test_orbita_admission import pilot
from test_profile_cycle import RUN
from tools import orbita_operator as operator
from tools.cycle_recovery import Recovery, fingerprint
from tools.deerflow_skills import bundle_digest
from tools.draft_orbita import PATHS
from tools.orbita_pilot_worker import PilotWindow
from tools.orbita_profile_check import REPRODUCTION


def test_implement_receives_complete_candidate_in_native_tool_message(tmp_path, monkeypatch):
    import os
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from tools.deerflow_engineering import NativeEngineeringRole
    from tools.verify_orbita_profile_check import load_bundle

    if root := os.getenv('ORBITA_OFFLINE_RECEIPTS'):
        base, modes = load_bundle(Path(root) / 'base.json', operator.PROFILE.project_tree)
    else:
        base = {p: (p.encode() + b'\n') * 500 for p in PATHS}
        modes = dict.fromkeys(base, '100644')
    candidate = operator.Candidate(base, modes, Recovery(tmp_path / 'state.sqlite'), RUN, '2026-12-03T00:00:00Z')
    bundle = Path('/bundle')
    role = NativeEngineeringRole(bundle, bundle / 'profiles/activation.json', operator.worker_config(bundle))
    received = []

    class Reader(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-reader'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            output = next((m for m in messages if m.type == 'tool' and m.name == 'read_candidate'), None)
            if output is None:
                reply = AIMessage(content='', tool_calls=[dict(name='read_candidate', args={}, id='read')])
            else:
                received.append(output.content)
                reply = AIMessage(content='{"status":"blocked"}')
            return ChatResult(generations=[ChatGeneration(message=reply)])

    monkeypatch.setattr('deerflow.subagents.executor.create_chat_model', lambda *a, **kw: Reader())
    role.execute('implement', 'implement', candidate.snapshot() | dict(criteria=['Read both files']), candidate.tools())
    assert len(received) == 1
    assert json.loads(received[0]) == candidate.snapshot() | dict(files={p: base[p].decode() for p in PATHS})


@pytest.mark.parametrize('changed', [False, True])
def test_blocked_implementation_consumes_no_repair_for_unchanged_tree(changed):
    from tools.deerflow_engineering import engineering_pass
    position = dict(head='a'*40, tree='b'*40)
    def execute(phase, skill, context, tools):
        if phase == 'plan':
            value = dict(plan={'criterion':['regression']})
        else:
            assert phase == 'implement'
            if changed:
                position.update(head='c'*40, tree='d'*40)
            value = dict(status='blocked', reason='could not finish')
        return dict(result=json.dumps(value))
    role = Mock()
    role.execute.side_effect = execute
    check = Mock(side_effect=lambda: position | dict(status='failure', checks=['regression']))
    result = engineering_pass(role, dict(criteria=['criterion']), [], position.copy, check, max_repairs=2)
    assert result['stop_reason'] == 'implementation_blocked'
    assert role.execute.call_count == (3 if changed else 2)
    assert check.call_count == (2 if changed else 1)
    assert json.loads(result['artifacts'][-1]['result'])['reason'] == 'could not finish'


def test_model_rechecks_permission_between_refresh_and_inference(monkeypatch):
    from tools import orbita_operator_model as provider
    packet = {'run':RUN}
    monkeypatch.setenv('SETUPAIV2_OPERATOR_RUN',RUN)
    monkeypatch.setenv('SETUPAIV2_OPERATOR_PACKET',fingerprint(packet))
    monkeypatch.setattr(provider, 'granted_packet', Mock(side_effect=[packet, {}]))
    async def refreshed(model, messages):
        return model._prepare_request(messages, None, None)
    monkeypatch.setattr(provider.ManagedCodexChatModel, '_agenerate', refreshed)
    with patch.object(provider.ManagedCodexChatModel, '_prepare_request') as inference:
        with pytest.raises(provider.CodexStopped, match='orbita_model_permission_missing'):
            model = object.__new__(provider.PilotCodexChatModel)
            asyncio.run(model._agenerate([]))
        inference.assert_not_called()


@pytest.mark.parametrize('recovery_case', ['fresh', 'plan', 'second_budget'])
def test_actor_writes_new_tree_and_restart_never_publishes_it(tmp_path, monkeypatch, capsys, recovery_case):
    recover_plan = recovery_case == 'plan'
    second_budget = recovery_case == 'second_budget'
    cycle, fixture, remote, _ = pilot(tmp_path, issue_number=64)
    project = cycle.project
    root = tmp_path / 'operator'
    root.mkdir()
    state = tmp_path / 'state'
    state.mkdir()
    token_file = tmp_path / 'fixture-token'
    token_file.write_text('offline')
    profile = project.draft.profile
    (root / 'base.json').write_text(json.dumps(dict(modes=project.file_modes,
        files={p:base64.b64encode(v).decode() for p,v in project.baseline.items()})))
    (root / 'issue.md').write_bytes(b'')
    packet = dict(repository=profile.repo, issue_number=64, criteria=['addition'], owner=cycle.owner, repository_id=7001, issue_node_id='issue-64',
        skills_bundle=bundle_digest(Path('/bundle')), body_digest=fingerprint(''),
        main_ci={'10':'.github/workflows/ci.yml','11':'.github/workflows/java.yml'})
    window = PilotWindow(Recovery(state / 'window.sqlite'), RUN)
    window.start()
    monkeypatch.setenv('SETUPAIV2_ORBITA_WORKER',window.worker)
    monkeypatch.setattr(operator, 'GITHUB_TOKEN_PATH', token_file)
    monkeypatch.setattr(operator, 'PROFILE', profile)
    # The pure grant verifier is tested against the pinned packet separately.
    monkeypatch.setattr(operator, 'granted_packet', lambda *args: packet)
    monkeypatch.setenv('SETUPAIV2_OPERATOR_PACKET', fingerprint(packet))
    effects = []
    def github(token, method, path, payload=None):
        if path == 'user':
            return dict(type='User',id=cycle.owner)
        if path.endswith('/git/commits/'+profile.revision):
            return dict(sha=profile.revision,tree=dict(sha=profile.project_tree),committer=dict(date='2026-12-03T00:00:00Z'))
        if path == 'graphql':
            return remote.github(['graphql'])[0]
        if method == 'POST':
            assert path.endswith('/issues/64/comments')
            return remote.post(profile.repo,64,payload['body'])
        if '&page=' in path:
            return remote.github(['--method','GET',path.rsplit('&page=',1)[0]])[0]
        return cycle.github(['--method','GET',path])
    red = dict(status='failed',tree=profile.project_tree,image=profile.image,container='f'*64,
        tracked_inputs_unchanged=True,network='none',stages=[dict(directory='.',command=list(REPRODUCTION[0][1]),
            exit=1,diagnostic='orbita64: stale success')])
    req = dict(run=RUN,tree=profile.project_tree,edits=None,deadline=asdict(window.runner_deadline()))
    generated = dict(zip(PATHS,['generated watcher','generated test']))
    new_tree = operator.tree_id(project.baseline | {k:v.encode() for k,v in generated.items()}, project.file_modes)
    reply = Mock(side_effect=[dict(binding=fingerprint(req),reports={'reproduction':red}),
        dict(binding=fingerprint(req | dict(tree=new_tree,edits=generated)),stop_reason='candidate_requires_it_review')])
    def role(_, phase, skill, context, tools):
        effects.append(phase)
        if phase == 'plan':
            if recover_plan and len(effects) == 1:
                raise ValueError('synthetic unconfirmed model response')
            value = dict(plan={'addition':['regression']})
        else:
            assert phase == 'implement'
            if second_budget and not packet.get('implementation_budget'):
                return dict(result='{"status":"attempted"}', role=phase, skill=skill)
            tool = next(t for t in tools if t.name=='write_candidate')
            tool.invoke(dict(watcher='generated watcher',verification_tests='generated test'))
            value = dict(changed=list(PATHS))
        return dict(result=json.dumps(value),role=phase,skill=skill)
    args = ['worker','--root',str(root),'--state',str(state),'--run',RUN]
    with (patch('setupaiv2_deerflow.auth.inspect_auth',new=AsyncMock(side_effect=TimeoutError)),
          patch('tools.cycle_closeout_https._request') as transport):
        assert operator.main(args) == 1
        assert json.loads(capsys.readouterr().out)['stop_reason'] == 'codex_auth_not_ready'
        transport.assert_not_called()
    with (patch('tools.cycle_closeout_https._request',side_effect=github),
          patch('setupaiv2_deerflow.auth.inspect_auth',new_callable=AsyncMock),
          patch('tools.deerflow_engineering.NativeEngineeringRole.execute',role),
          patch.object(operator,'message',reply)):
        if second_budget:
            reply.side_effect = [dict(binding=fingerprint(req), reports={'reproduction':red})] * 4
            assert operator.main(args) == 1
            store = window.recovery
            previous = store.progress('profile:' + RUN)
            assert previous['stop_reason'] == 'repair_budget_exhausted'
            claim = previous['claim']
            packet.update(issue_claimed=True, new_window=True, implementation_budget=2, live_authorized=True)
            monkeypatch.setattr(operator.resume, 'RUN', RUN)
            monkeypatch.setattr(operator.resume, 'CLAIM_ID', claim['claim_id'])
            monkeypatch.setattr(operator.resume, 'EXHAUSTED_PROFILE', fingerprint(previous))
            store.progress('operator-launch:'+RUN, operator.resume.EXHAUSTED_LAUNCH)
            monkeypatch.setenv('SETUPAIV2_OPERATOR_PACKET', fingerprint(packet))
            operator.resume.bind_second_budget(store, RUN, 'fixture-launch', operator.resume.OLD_LAUNCH,
                                               lambda _: None, window=window, packet=packet)
            req['deadline'] = asdict(window.runner_deadline())
            reply.side_effect = [dict(binding=fingerprint(req),reports={'reproduction':red}),
                dict(binding=fingerprint(req | dict(tree=new_tree,edits=generated)),stop_reason='candidate_requires_it_review')]
        if recover_plan:
            assert operator.main(args) == 1
            previous = window.recovery.progress('profile:' + RUN)
            assert previous['stop_reason'] == 'phase_unconfirmed'
            start = window.recovery.progress(window.key)
            claim = previous['claim']
            monkeypatch.setattr(operator.resume, 'CLAIM_ID', claim['claim_id'])
            monkeypatch.setattr(operator.resume, 'STOPPED_PROFILE', fingerprint(previous))
            packet.update(issue_claimed=True)
            monkeypatch.setenv('SETUPAIV2_OPERATOR_PACKET', fingerprint(packet))
            expiring = Mock()
            expiring.remaining.side_effect = [1, operator.PilotStop('pilot_deadline_exceeded')]
            with pytest.raises(operator.PilotStop, match='pilot_deadline_exceeded'):
                operator.resume.resume_plan(window.recovery, RUN, packet, 'fixture', expiring)
            assert window.recovery.progress('profile:' + RUN) == previous
            assert window.recovery.progress('plan-recovery:' + RUN) is None
        assert operator.main(args) == 1
        result = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
        assert result['stop_reason'] == 'candidate_requires_it_review'
        assert window.recovery.progress('operator-edits:'+RUN) == dict(zip(PATHS,['generated watcher','generated test']))
        expected = ['plan','plan','implement'] if recover_plan else ['plan','implement']
        if second_budget:
            expected = ['plan'] + ['implement'] * 4
            assert store.progress('budget-1:profile:' + RUN) == previous
            assert store.progress('profile:' + RUN)['claim'] == claim
        assert remote.effects == ['claim'] and effects == expected
        if recover_plan:
            assert window.recovery.progress(window.key) == start
            assert window.recovery.progress('profile:' + RUN)['claim'] == claim
            assert window.recovery.progress('plan-recovery:' + RUN)['prior_profile'] == previous
        assert operator.main(args) == 1
        assert window.recovery.progress('profile:'+RUN)['stop_reason'] == 'candidate_requires_it_review'
        assert remote.effects == ['claim'] and effects == expected
