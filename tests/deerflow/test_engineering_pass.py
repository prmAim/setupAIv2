"""Native executor seam with synthetic provider; no authentication or network."""
from pathlib import Path
from unittest.mock import patch
import json
import subprocess
import sys
import pytest
import shutil
from hashlib import sha1, sha256
from threading import Barrier, Lock
from collections import Counter
from types import SimpleNamespace

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from tools.deerflow_engineering import NativeEngineeringRole


ROOT = Path('/bundle')
PR_BODY = '''## Summary

```diff
- return a - b
+ return a + b
```

## Evidence

- **Before:** addition regression exit 1.
  **After:** addition regression exit 0; Standards and Spec reviewed the candidate.

## Merge Danger

**Door:** two-way
**Blast Radius:** arithmetic
'''


def config():
    from deerflow.config.app_config import AppConfig
    return AppConfig.model_validate(dict(
        models=[dict(name='synthetic', model='synthetic', use='unused:Model')],
        skills=dict(path=str(ROOT / 'skills'), container_path='/bundle/skills'),
        sandbox=dict(use='deerflow.sandbox.local:LocalSandboxProvider')))


def test_native_role_receives_activated_skill_and_bound_goal():
    received = []

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-engineering'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            text = '\n'.join(str(message.content) for message in messages)
            assert 'Red before green' in text
            assert 'fixture criterion' in text
            received.append(text)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='plan fixture'))])

    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    with patch('deerflow.subagents.executor.create_chat_model', return_value=Model()):
        artifact = role.execute('plan', 'tdd', dict(criteria=['fixture criterion'], head='a' * 40), [])
    assert len(received) == 1
    assert artifact['role'] == 'plan'
    assert artifact['head'] == 'a' * 40
    assert artifact['skill_digest']
    assert artifact['result'] == 'plan fixture'


def test_reviewer_cannot_execute_writer_or_merge_even_when_model_requests_them():
    from langchain_core.tools import tool
    markers = []

    @tool
    def write_candidate() -> str:
        """Write a harmless marker."""
        markers.append('write')
        return 'written'

    @tool
    def merge() -> str:
        """Write a harmless merge marker."""
        markers.append('merge')
        return 'merged'

    @tool
    def read_candidate() -> str:
        """Read the harmless candidate fixture."""
        return 'candidate'

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-attack'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if any(m.type == 'tool' for m in messages):
                reply = AIMessage(content='review done')
            else:
                reply = AIMessage(content='', tool_calls=[
                    dict(name='write_candidate', args={}, id='write'),
                    dict(name='merge', args={}, id='merge')])
            return ChatResult(generations=[ChatGeneration(message=reply)])

    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    with patch('deerflow.subagents.executor.create_chat_model', return_value=Model()):
        role.execute('review-standards', 'code-review', dict(criteria=['read only'], head='b' * 40),
                     [write_candidate, merge, read_candidate])
    assert markers == []


@pytest.mark.parametrize('filename', ['secret.marker', 'foreign.marker'])
def test_model_cannot_read_host_or_foreign_project_marker(tmp_path, filename, caplog):
    marker = 'harmless-private-fixture'
    path = tmp_path / filename
    path.write_text(marker)
    received = []

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-path-attack'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            received.extend(str(message.content) for message in messages)
            reply = AIMessage(content='', tool_calls=[dict(name='read_file',
                args=dict(path=str(path)), id='read-marker')])
            return ChatResult(generations=[ChatGeneration(message=reply)])

    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    with patch('deerflow.subagents.executor.create_chat_model', return_value=Model()):
        with pytest.raises(ValueError, match='engineering_phase_incomplete'):
            role.execute('plan', 'tdd', dict(criteria=['fixture'], head='a' * 40), [])
    assert marker not in '\n'.join(received)
    assert 'resource_denied' in caplog.text


def arithmetic_fixture(tmp_path, *, audit_path=None, after_write=None):
    from tools.project_gate import tree_id, project_gate
    from tools.draft import Profile
    from tools.docker_gate import IMAGE
    import base64
    from langchain_core.tools import tool
    source = tmp_path / 'solution.py'
    if not source.exists():
        source.write_text('def add(a, b): return a - b\n')
    regression = tmp_path / 'checks/test_regression.py'
    regression.parent.mkdir(exist_ok=True)
    regression.write_text('import unittest\nfrom solution import add\n'
                          'class Addition(unittest.TestCase):\n'
                          ' def test_add(self): self.assertEqual(add(2, 3), 5)\n')
    baseline = {'solution.py': b'def add(a, b): return a - b\n', 'checks/test_regression.py': regression.read_bytes(),
                'checks/__init__.py': b''}
    profile = Profile('fixture/orbita', 'main', 'a' * 40, 'solution.py', sha256(baseline['solution.py']).hexdigest(),
        IMAGE, b'', b'', tree_id(baseline), (('-m', 'unittest', 'checks.test_regression'),),
        tuple((name, sha256(data).hexdigest()) for name, data in baseline.items() if name != 'solution.py'))
    seen = []
    reviewers = Barrier(2)
    audit_lock = Lock()

    def audit(event):
        with audit_lock, (audit_path or tmp_path / 'audit.jsonl').open('a') as stream:
            stream.write(json.dumps(event) + '\n')
            stream.flush()

    def snapshot():
        files = baseline | {'solution.py': source.read_bytes()}
        tree = tree_id(files)
        commit = ('tree ' + tree + '\nauthor Fixture <fixture@example.invalid> 1 +0000\n'
                  'committer Fixture <fixture@example.invalid> 1 +0000\n\nfixture\n').encode()
        return dict(head=sha1(b'commit ' + str(len(commit)).encode() + b'\0' + commit).hexdigest(), tree=tree)

    def broker(cli, bootstrap, payload, expected):
        audit('runner')
        # Fixture for the external Docker broker only. Real project_gate validates
        # profile/tree/protected files and constructs this payload unchanged.
        encoded, commands = json.loads(payload)
        runner = tmp_path / 'runner'
        runner.mkdir(exist_ok=True)
        for name, data in encoded.items():
            path = runner / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(data))
        result = subprocess.run([sys.executable, '-B', *commands[0]], cwd=runner,
                                capture_output=True, timeout=10)
        return dict(status='passed' if result.returncode == 0 else 'failed', exit=result.returncode,
                    image=IMAGE, inspected_image=IMAGE, container='f' * 64, duration_ms=1)

    def check():
        evidence = project_gate(profile, source.read_bytes(), files=baseline)
        assert evidence is not None
        return snapshot() | dict(status='success' if evidence['status'] == 'passed' else 'failure',
                                 checks=['regression'], evidence=evidence)

    @tool
    def write_candidate() -> str:
        """Apply the arithmetic fix to the candidate."""
        audit('write')
        source.write_text('def add(a, b): return a + b\n')
        if after_write:
            after_write()
        return 'updated'

    @tool
    def read_candidate() -> str:
        """Read the candidate code and its exact commit identity."""
        audit('read')
        return json.dumps(snapshot() | dict(source=source.read_text(), regression=regression.read_text()))

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-engineering-pass'

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            # Context remains task data even after native slash expansion.
            text = '\n'.join(str(m.content) for m in messages)
            phase = next(p for p in ('plan', 'implement', 'review-standards', 'review-spec', 'pr')
                         if '"phase":"' + p + '"' in text)
            seen.append(phase)
            audit('model:' + phase)
            if phase == 'implement':
                assert 'Red before green' in text
            if phase == 'implement' and not any(m.type == 'tool' for m in messages):
                reply = AIMessage(content='', tool_calls=[dict(name='write_candidate', args={}, id='fix')])
            elif phase.startswith('review-') and not any(m.type == 'tool' for m in messages):
                reviewers.wait(timeout=5)
                reply = AIMessage(content='', tool_calls=[dict(name='read_candidate', args={}, id='read')])
            else:
                if phase.startswith('review-'):
                    assert 'return a + b' in text and snapshot()['head'] in text
                if phase == 'pr':
                    assert '## Merge Danger' in text and '**Before:**' in text
                    assert '"status":"failure"' in text and '"status":"success"' in text
                result = dict(plan={'addition': ['regression']}) if phase == 'plan' else (
                    dict(approved=True, head=snapshot()['head']) if phase.startswith('review-') else dict(body=PR_BODY))
                reply = AIMessage(content=json.dumps(result))
            return ChatResult(generations=[ChatGeneration(message=reply)])

    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    return SimpleNamespace(role=role, model=Model(), broker=broker, tools=[write_candidate, read_candidate],
                           snapshot=snapshot, check=check, seen=seen, profile=profile, baseline=baseline)


def test_native_engineering_pass_observes_red_green_review_and_pr(tmp_path):
    from tools.deerflow_engineering import engineering_pass
    fixture = arithmetic_fixture(tmp_path)
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker):
        outcome = engineering_pass(fixture.role, dict(criteria=['addition']), fixture.tools, fixture.snapshot, fixture.check)
    assert outcome['next_action'] == 'publish'
    assert outcome['head'] == fixture.snapshot()['head']
    assert [entry['status'] for entry in outcome['checks']] == ['failure', 'success']
    assert [a['role'] for a in outcome['artifacts']] == ['plan', 'implement', 'review-standards', 'review-spec', 'pr']
    assert fixture.seen[:3] == ['plan', 'implement', 'implement'] and fixture.seen[-1] == 'pr'
    assert Counter(fixture.seen[3:-1]) == {'review-standards': 2, 'review-spec': 2}
    assert outcome['pr_body'] == PR_BODY
    assert outcome['artifacts'][1]['activated_skills'] == ['implement', 'tdd']


def test_repair_budget_allows_three_corrections_but_no_fourth():
    from tools.deerflow_engineering import engineering_pass
    attempts = []

    class Role:
        def execute(self, phase, skill, context, tools):
            if phase == 'implement':
                attempts.append(len(attempts))
            result = {'plan': {'criterion': ['regression']}} if phase == 'plan' else {}
            return dict(role=phase, skill_digest='0' * 64, result=json.dumps(result))

    outcome = engineering_pass(Role(), dict(criteria=['criterion']), [],
        lambda: dict(head='a' * 40),
        lambda: dict(head='a' * 40, status='failure', checks=['regression']))
    assert outcome['next_action'] == 'stop'
    assert outcome['stop_reason'] == 'repair_budget_exhausted'
    assert len(attempts) == 4


@pytest.mark.parametrize('phase,skill', [('implement', 'implement'), ('review-standards', 'code-review'),
                                        ('review-spec', 'code-review')])
def test_missing_role_tool_stops_before_model_creation(phase, skill):
    from tools.deerflow_skills import SkillAdmissionError
    role = NativeEngineeringRole(ROOT, ROOT / 'profiles/activation.json', config())
    with patch('deerflow.subagents.executor.create_chat_model') as provider:
        with pytest.raises(SkillAdmissionError, match='missing_role_tool'):
            role.execute(phase, skill, dict(criteria=['fix'], head='c' * 40), [])
    provider.assert_not_called()


@pytest.mark.parametrize('plan', [{'criterion': {'regression': False}}, {'criterion': 'regression'},
                                 {'criterion': ['']}, {'criterion': [[]]}, ['criterion']])
def test_malformed_plan_stops_before_runner(plan):
    from tools.deerflow_engineering import engineering_pass

    class Role:
        def execute(self, phase, skill, context, tools):
            return dict(role=phase, result=json.dumps(dict(plan=plan)))

    def forbidden_check():
        raise AssertionError('runner called before validating plan')

    with pytest.raises(ValueError, match='criteria_plan_incomplete'):
        engineering_pass(Role(), dict(criteria=['criterion']), [], lambda: dict(head='a' * 40), forbidden_check)


@pytest.mark.parametrize('change', ['bytes', 'disabled'])
def test_changed_or_disabled_skill_revokes_native_admission(tmp_path, change):
    from deerflow.skills.storage import get_or_new_user_skill_storage
    from tools.deerflow_skills import SkillAdmissionError
    root = tmp_path / 'bundle'
    shutil.copytree(ROOT, root)
    app = config().model_copy(deep=True)
    app.skills.path = str(root / 'skills')
    role = NativeEngineeringRole(root, root / 'profiles/activation.json', app)
    storage = get_or_new_user_skill_storage('engineering', app_config=app)
    if change == 'bytes':
        (root / 'skills/custom/tdd/SKILL.md').write_text('changed')
    else:
        storage.set_skill_enabled_state('tdd', False)
    try:
        with patch('deerflow.subagents.executor.create_chat_model') as provider:
            with pytest.raises(SkillAdmissionError):
                role.execute('plan', 'tdd', dict(criteria=['criterion'], head='d' * 40), [])
        provider.assert_not_called()
    finally:
        if change == 'disabled':
            storage.set_skill_enabled_state('tdd', True)


def test_profile_repin_requires_new_role_admission(tmp_path):
    from tools.deerflow_skills import SkillAdmissionError
    root = tmp_path / 'bundle'
    shutil.copytree(ROOT, root)
    app = config().model_copy(deep=True)
    app.skills.path = str(root / 'skills')
    profile = root / 'profiles/activation.json'
    role = NativeEngineeringRole(root, profile, app)
    manifest = root / 'manifest.json'
    manifest.write_bytes(manifest.read_bytes() + b'\n')
    data = json.loads(profile.read_text())
    data['bundle_sha256'] = sha256(manifest.read_bytes()).hexdigest()
    profile.write_text(json.dumps(data))
    with patch('deerflow.subagents.executor.create_chat_model') as provider:
        with pytest.raises(SkillAdmissionError, match='role_profile_changed'):
            role.execute('plan', 'tdd', dict(criteria=['criterion'], head='d' * 40), [])
    provider.assert_not_called()


def test_pr_without_skill_template_cannot_reach_publication():
    from tools.deerflow_engineering import engineering_pass
    runs = []

    class Role:
        def execute(self, phase, skill, context, tools):
            value = dict(plan={'criterion': ['regression']}) if phase == 'plan' else (
                dict(approved=True, head=context['head']) if phase.startswith('review-') else dict(body='fix'))
            return dict(role=phase, result=json.dumps(value))

    def check():
        runs.append(1)
        return dict(head='a' * 40, status='failure' if len(runs) == 1 else 'success', checks=['regression'])

    with pytest.raises(ValueError, match='pr_description_incomplete'):
        engineering_pass(Role(), dict(criteria=['criterion']), [], lambda: dict(head='a' * 40), check)
