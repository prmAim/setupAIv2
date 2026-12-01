"""Three-process offline native lead/child recovery probe; no live model."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from tools.verify_deerflow_resume import require, initial_progress


def worker(root, phase):
    from unittest.mock import patch
    from deerflow.agents.factory import create_deerflow_agent
    from langchain.agents.middleware import AgentMiddleware, hook_config
    from langchain_core.language_models import BaseChatModel
    from langgraph.checkpoint.sqlite import SqliteSaver
    from tools.cycle_recovery import Recovery
    from tools.deerflow_cycle_state import CycleState
    from tools.engineering_resume import resume_engineering
    from test_engineering_pass import arithmetic_fixture

    fixture = arithmetic_fixture(root)

    class CrashRecovery(Recovery):
        def progress(self, run, update=None):
            result = super().progress(run, update)
            if (phase == 'crash' and update is not None
                    and update.get('records', {}).get('role:implement:0', {}).get('status') == 'completed'):
                os._exit(73)
            return result

    recovery = CrashRecovery(root / 'controller.sqlite')

    class NeverModel(BaseChatModel):
        @property
        def _llm_type(self):
            return 'must-not-call-lead-provider'

        def _generate(self, *args, **kwargs):
            raise AssertionError('unexpected lead inference')

    def resume(goal):
        return resume_engineering(recovery, 'fixture', fixture.role, goal, fixture.tools,
                                  fixture.snapshot, fixture.check, profile_revision='fixture-v1')

    class Engineering(AgentMiddleware):
        state_schema = CycleState

        @hook_config(can_jump_to=['end'])
        def before_model(self, state, runtime):
            progress = state['cycle']
            result = resume(progress['engineering_goal'])
            saved = recovery.progress('engineering:fixture')
            return dict(jump_to='end', cycle=progress | dict(
                next_action=result['next_action'], engineering=saved))

    config = dict(configurable=dict(thread_id='fixture'))
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker), \
            SqliteSaver.from_conn_string(str(root / 'native.sqlite')) as saver:
        agent = create_deerflow_agent(NeverModel(), tools=[], middleware=[Engineering()],
                                     state_schema=CycleState, checkpointer=saver)
        if phase == 'crash':
            goal = dict(criteria=['addition'], decisions=['approved arithmetic seam'])
            progress = initial_progress('orbita') | dict(engineering_goal=goal)
            agent.invoke(dict(messages=[dict(role='user', content='offline fixture')], cycle=progress), config)
            raise AssertionError('crash hook not reached')
        state = agent.get_state(config)
        if phase == 'resume':
            require(bool(state.next), 'native phase was not checkpointed')
            agent.invoke(None, config)
            os._exit(74)
        require(not state.next, 'native phase still pending')
        progress = state.values['cycle']
        saved = progress['engineering']
        require(saved['binding']['goal'] == progress['engineering_goal'], 'goal lost')
        require(saved['binding']['bundle'] and saved['binding']['skill_profile'], 'bundle binding lost')
        require(saved['outcome']['next_action'] == 'publish', 'engineering pass incomplete')
        require(resume(progress['engineering_goal']) == saved['outcome'], 'replay changed outcome')
        counts = Counter(json.loads(line) for line in (root / 'audit.jsonl').read_text().splitlines())
        require(counts == Counter({'runner': 2, 'write': 1, 'read': 2, 'model:plan': 1,
            'model:implement': 2, 'model:review-standards': 2, 'model:review-spec': 2,
            'model:pr': 1}), 'confirmed model/tool calls repeated: ' + str(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', choices=['crash', 'resume', 'verify'])
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    if args.worker:
        worker(args.root, args.worker)
        return
    with tempfile.TemporaryDirectory(prefix='engineering-resume-') as folder:
        for phase, expected in [('crash', 73), ('resume', 74), ('verify', 0)]:
            result = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_engineering_resume',
                '--worker', phase, '--root', folder], capture_output=True, text=True, timeout=120)
            require(result.returncode == expected,
                    f'{phase}: exit {result.returncode}; {result.stderr[-5000:]}')
    print(json.dumps(dict(status='passed', processes=3, native_lead=True, native_children=True,
        synthetic_model_calls=8, candidate_writes=1, runner_calls=2, live_model_calls=0)))


if __name__ == '__main__':
    main()
