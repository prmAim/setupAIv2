"""Checkpoint-to-native-executor boundary, without live credentials."""
from unittest.mock import AsyncMock, patch
import json
import pytest

from tools.cycle_recovery import Recovery
from tools.engineering_resume import resume_engineering
from test_engineering_pass import arithmetic_fixture


@pytest.mark.parametrize('deadline', [True, False])
def test_native_codex_failure_survives_restart_without_resending(tmp_path, monkeypatch, deadline):
    from setupaiv2_deerflow.codex import CodexChatModel, CodexStopped, ManagedCodexChatModel
    from test_managed_codex import write_auth

    fixture = arithmetic_fixture(tmp_path)
    original = type(fixture.model)._generate
    requests = []
    write_auth(tmp_path / 'codex')
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'codex'))
    upstream = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(CodexChatModel, '_agenerate', upstream)

    def timeout_on_implement(self, messages, *args, **kwargs):
        if any('"phase":"implement"' in str(m.content) for m in messages):
            requests.append('implement')
            if deadline:
                return ManagedCodexChatModel()._generate(messages)
            raise CodexStopped('codex_request_deadline; private-fixture-detail')
        return original(self, messages, *args, **kwargs)

    monkeypatch.setattr(type(fixture.model), '_generate', timeout_on_implement)
    path = tmp_path / 'state.sqlite'
    def enter():
        return resume_engineering(Recovery(path), 'run', fixture.role, dict(criteria=['addition']),
                                  fixture.tools, fixture.snapshot, fixture.check, profile_revision='v1')

    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        with pytest.raises(ValueError):
            enter()
        with pytest.raises(ValueError, match='phase_unconfirmed'):
            enter()
    state = Recovery(path).progress('engineering:run')
    record = state['records']['role:implement:0']
    assert state['stop_reason'] == 'phase_unconfirmed' and record['status'] == 'started'
    assert record.get('failure_reason') == ('codex_request_deadline' if deadline else None)
    assert upstream.await_count == int(deadline)
    assert 'private-fixture-detail' not in json.dumps(state)
    assert 'result' not in record and requests == ['implement']


def test_confirmed_native_pass_is_not_reexecuted_by_new_controller(tmp_path):
    fixture = arithmetic_fixture(tmp_path)
    path = tmp_path / 'state.sqlite'
    goal = dict(criteria=['addition'], decisions=['fixture seam approved'])
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        first = resume_engineering(Recovery(path), 'run', fixture.role, goal, fixture.tools,
                                   fixture.snapshot, fixture.check, profile_revision='fixture-v1')
        count = len(fixture.seen)
        second = resume_engineering(Recovery(path), 'run', fixture.role, goal, fixture.tools,
                                    fixture.snapshot, fixture.check, profile_revision='fixture-v1')
    assert first == second
    assert first['next_action'] == 'publish'
    assert len(fixture.seen) == count == 8


def test_resume_after_confirmed_implementation_keeps_native_progress(tmp_path):
    class Crash(BaseException):
        pass

    class CrashAfterImplementation(Recovery):
        def progress(self, run, update=None):
            result = super().progress(run, update)
            if update and update.get('records', {}).get('role:implement:0', {}).get('status') == 'completed':
                raise Crash()
            return result

    fixture = arithmetic_fixture(tmp_path)
    path = tmp_path / 'state.sqlite'
    goal = dict(criteria=['addition'], decisions=['fixture seam approved'])
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        with pytest.raises(Crash):
            resume_engineering(CrashAfterImplementation(path), 'run', fixture.role, goal, fixture.tools,
                               fixture.snapshot, fixture.check, profile_revision='fixture-v1')
        result = resume_engineering(Recovery(path), 'run', fixture.role, goal, fixture.tools,
                                    fixture.snapshot, fixture.check, profile_revision='fixture-v1')
    assert result['next_action'] == 'publish'
    assert len(fixture.seen) == 8
    state = Recovery(path).progress('engineering:run')
    assert state['binding']['goal'] == goal
    assert state['records']['role:implement:0']['result']['activated_skills'] == ['implement', 'tdd']


def test_blocked_replay_uses_historical_checks_after_tree_was_restored(tmp_path, monkeypatch):
    class Crash(BaseException):
        pass

    class AfterSecondImplementation(Recovery):
        def progress(self, run, update=None):
            saved = super().progress(run, update)
            record = (update or {}).get('records', {}).get('role:implement:1', {})
            if record.get('status') == 'completed':
                raise Crash()
            return saved

    fixture = arithmetic_fixture(tmp_path)
    original, changed = 'a' * 40, 'b' * 40
    candidate = dict(head='c' * 40, tree=original)
    implementations, checks = [], []

    def execute(phase, skill, context, tools):
        if phase == 'plan':
            return dict(result=json.dumps(dict(plan={'addition': ['regression']})))
        assert phase == 'implement'
        implementations.append(candidate['tree'])
        candidate['tree'] = changed if len(implementations) == 1 else original
        return dict(result=json.dumps(dict(status='blocked')))

    def check():
        checks.append(candidate['tree'])
        return candidate | dict(status='failure', checks=['regression'])

    monkeypatch.setattr(fixture.role, 'execute', execute)
    path = tmp_path / 'state.sqlite'
    args = ('run', fixture.role, dict(criteria=['addition']), fixture.tools, candidate.copy, check)
    with pytest.raises(Crash):
        resume_engineering(AfterSecondImplementation(path), *args, profile_revision='v1', max_repairs=2)
    saved = Recovery(path).progress('engineering:run')
    assert saved['records']['check:1']['result']['tree'] == changed
    assert saved['records']['snapshot:2']['result']['tree'] == changed
    assert 'snapshot:3' not in saved['records']
    assert saved['candidate']['tree'] == original
    result = resume_engineering(Recovery(path), *args, profile_revision='v1', max_repairs=2)
    assert result['stop_reason'] == 'implementation_blocked'
    assert implementations == checks == [original, changed, original]


def test_legacy_check_on_unchanged_blocked_tree_cannot_start_fresh_repair(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from tools.deerflow_engineering import engineering_pass

    class Crash(BaseException):
        pass

    class AfterHistoricalCheck(Recovery):
        def progress(self, run, update=None):
            saved = super().progress(run, update)
            if (update or {}).get('records', {}).get('check:1', {}).get('status') == 'completed':
                raise Crash()
            return saved

    fixture = arithmetic_fixture(tmp_path)
    execute = Mock(side_effect=[dict(result='{"plan":{"addition":["regression"]}}'),
                                dict(result='{"status":"blocked"}')])
    monkeypatch.setattr(fixture.role, 'execute', execute)
    candidate = dict(head='c' * 40, tree='a' * 40)
    check = Mock(return_value=candidate | dict(status='failure', checks=['regression']))
    args = ('run', fixture.role, dict(criteria=['addition']), fixture.tools, candidate.copy, check)
    path = tmp_path / 'state.sqlite'

    def legacy_pass(*args, **kwargs):
        return engineering_pass(*args, **(kwargs | dict(blocked_unchanged=lambda *_: False)))

    with patch('tools.deerflow_engineering.engineering_pass', legacy_pass), pytest.raises(Crash):
        resume_engineering(AfterHistoricalCheck(path), *args, profile_revision='v1')
    result = resume_engineering(Recovery(path), *args, profile_revision='v1')
    assert result['stop_reason'] == 'implementation_blocked'
    assert execute.call_count == check.call_count == 2


def test_disabled_skill_revokes_completed_checkpoint_admission(tmp_path):
    from deerflow.skills.storage import get_or_new_user_skill_storage
    from tools.deerflow_skills import SkillAdmissionError
    fixture = arithmetic_fixture(tmp_path)
    path = tmp_path / 'state.sqlite'
    goal = dict(criteria=['addition'])
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        resume_engineering(Recovery(path), 'run', fixture.role, goal, fixture.tools,
                           fixture.snapshot, fixture.check, profile_revision='fixture-v1')
        storage = get_or_new_user_skill_storage('engineering', app_config=fixture.role.app_config)
        storage.set_skill_enabled_state('tdd', False)
        try:
            with pytest.raises(SkillAdmissionError):
                resume_engineering(Recovery(path), 'run', fixture.role, goal, fixture.tools,
                                   fixture.snapshot, fixture.check, profile_revision='fixture-v1')
        finally:
            storage.set_skill_enabled_state('tdd', True)


@pytest.mark.parametrize('phase,marker', [('clarify', 'design tree'), ('spec', 'Problem Statement'),
                                         ('tickets', 'blocking edges')])
def test_planning_skill_uses_saved_decision_and_transitive_resources(tmp_path, phase, marker):
    from tools.engineering_resume import EngineeringCheckpoint, prepare_planning
    from tools.deerflow_engineering import NativeEngineeringRole
    from test_engineering_pass import ROOT, config
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    import json
    calls = []

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-planning'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            text = '\n'.join(str(m.content) for m in messages)
            assert marker in text and 'owner approved fixture seam' in text
            if phase == 'clarify':
                assert 'Domain Modeling' in text
            calls.append(phase)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps(
                dict(body='Prepared fixture ' + phase, questions=[]))))])

    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    checkpoint = EngineeringCheckpoint(Recovery(tmp_path / 'state.sqlite'), 'run', {'goal': 'fixture'})
    requirements = {'seam': 'Approve fixture seam'}
    context = dict(criteria=['fixture'], head='a' * 40)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=Model()):
        with pytest.raises(ValueError, match='human_required'):
            prepare_planning(checkpoint, role, phase, context, [], requirements)
        assert calls == []
        checkpoint.record_decision('seam', 'owner approved fixture seam',
                                   scope=checkpoint.state['questions']['seam']['scope'])
        result = prepare_planning(checkpoint, role, phase, context, [], requirements)
        assert prepare_planning(checkpoint, role, phase, context, [], requirements) == result
    assert calls == [phase]
    assert result['next_action'] == 'planning_prepared'


def test_new_planning_question_survives_restart_without_repeating_native_call(tmp_path):
    from tools.engineering_resume import EngineeringCheckpoint, prepare_planning
    from tools.deerflow_engineering import NativeEngineeringRole
    from test_engineering_pass import ROOT, config
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    import json
    calls = []

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-owner-question'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            calls.append(1)
            text = '\n'.join(str(m.content) for m in messages)
            questions = [] if 'approved retention' in text else [dict(name='retention', question='Approve retention?')]
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content=json.dumps(dict(body='Prepared fixture', questions=questions))))])

    path = tmp_path / 'state.sqlite'
    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    context = dict(criteria=['fixture'], head='a' * 40)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=Model()):
        checkpoint = EngineeringCheckpoint(Recovery(path), 'run', {'goal': 'fixture'})
        with pytest.raises(ValueError, match='human_required'):
            prepare_planning(checkpoint, role, 'spec', context, [], {})
        checkpoint = EngineeringCheckpoint(Recovery(path), 'run', {'goal': 'fixture'})
        with pytest.raises(ValueError, match='human_required'):
            prepare_planning(checkpoint, role, 'tickets', context, [], {})
        assert calls == [1]
        checkpoint.record_decision('retention', 'approved retention',
                                  scope=checkpoint.state['questions']['retention']['scope'])
        assert prepare_planning(checkpoint, role, 'spec', context, [], {})['next_action'] == 'planning_prepared'
        assert calls == [1, 1]
