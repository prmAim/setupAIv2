"""Pair-scoped subscription provider; no pilot grant or paid API fallback."""
from contextvars import ContextVar
from threading import Event
import httpx

from deerflow.models.openai_codex_provider import _CodexResponseCollector
from setupaiv2_deerflow.codex import CodexStopped, ManagedCodexChatModel
from tools.deerflow_engineering import NativeEngineeringRole
from tools.orbita_operator import worker_config


_scope = ContextVar('pair_model_scope', default=None)


def check_pair_turn():
    scope = _scope.get()
    if scope is None or not scope[1].is_set():
        raise CodexStopped('orbita_model_permission_missing')
    try:
        if scope[0]() is not True:
            raise ValueError('permission_missing')
    except Exception:
        raise CodexStopped('orbita_model_permission_missing') from None


class PairCodexChatModel(ManagedCodexChatModel):
    async def _agenerate(self, *args, **kwargs):
        check_pair_turn()
        return await super()._agenerate(*args, **kwargs)

    def _prepare_request(self, *args, **kwargs):
        check_pair_turn()
        return super()._prepare_request(*args, **kwargs)

    async def _astream_response(self, headers, payload):
        collector = _CodexResponseCollector()
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            check_pair_turn()
            async with client.stream('POST', 'https://chatgpt.com/backend-api/codex/responses',
                                     headers=headers, json=payload, timeout=90) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    data = self._parse_sse_data_line(line)
                    if data and collector.feed(data):
                        break
        check_pair_turn()
        return collector.finish()


class PairEngineeringRole(NativeEngineeringRole):
    def __init__(self, bundle, guard):
        config = worker_config(bundle)
        config.models[0].use = 'tools.orbita_pair_provider:PairCodexChatModel'
        super().__init__(bundle, bundle / 'profiles/activation.json', config)
        self.guard = guard

    def execute(self, role, skill, context, tools):
        if role not in ('plan', 'implement', 'review-result', 'review-published'):
            raise ValueError('queue_model_stage_closed')
        active = Event()
        active.set()
        token = _scope.set((self.guard, active))
        try:
            check_pair_turn()
            return super().execute(role, skill, context, tools)
        finally:
            active.clear()
            _scope.reset(token)
