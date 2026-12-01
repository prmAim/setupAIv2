"""Native DeerFlow subagent receives a recovered goal, without parent chat."""
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from tools.cycle_recovery import Recovery, canonical, fingerprint
from tools.verify_cycle_publication import GOAL, FILES, RUN


def main():
    from deerflow.config.app_config import AppConfig
    from deerflow.subagents.config import SubagentConfig
    from deerflow.subagents.executor import SubagentExecutor, SubagentStatus
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    received = []
    class SyntheticModel(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-delegation'
        def bind_tools(self, tools, **kwargs):
            return self
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            human = [message.content for message in messages if message.type == 'human']
            assert len(human) == 1 and canonical(GOAL) in human[0]
            received.append(fingerprint(GOAL))
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='goal received'))])

    with tempfile.TemporaryDirectory() as tmp:
        store = Recovery(Path(tmp) / 'package.sqlite')
        store.save(RUN, GOAL, FILES, {}, 'delegate')
        recovered = Recovery(Path(tmp) / 'package.sqlite').read(RUN)
        config = AppConfig.model_validate({'models': [{'name': 'synthetic', 'model': 'synthetic', 'use': 'unused:Model'}],
                                           'sandbox': {'use': 'deerflow.sandbox.local:LocalSandboxProvider'}})
        executor = SubagentExecutor(SubagentConfig(name='offline-goal', description='Verify recovered goal',
            system_prompt='Read the supplied goal.', tools=[], skills=[], model='synthetic', max_turns=2),
            tools=[], app_config=config, thread_id=RUN, run_id=RUN,
            acceptance_criteria=recovered['goal']['criteria'])
        # Replace only the model-provider boundary. Native executor, message
        # assembly, isolated event loop and middleware all execute normally.
        with patch('deerflow.subagents.executor.create_chat_model', return_value=SyntheticModel()):
            result = executor.execute(canonical(recovered['goal']))
        assert result.status == SubagentStatus.COMPLETED, (result.status, result.error)
        assert received == [recovered['goal_digest']]
        print(json.dumps(dict(status='passed', native_subagent=True, goal_digest=received[0],
                              synthetic_model_calls=1, live_calls=0)))


if __name__ == '__main__':
    main()
