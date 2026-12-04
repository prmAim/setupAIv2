"""Subscription model restricted to execution of the sealed read-only review."""
from contextvars import ContextVar
from threading import Event

from setupaiv2_deerflow.codex import CodexStopped, ManagedCodexChatModel

from tools.deerflow_engineering import NativeEngineeringRole
from tools.orbita_operator import worker_config
from tools.orbita_review_worker import read_grant, valid_invocation


_current_review = ContextVar('orbita_exact_review', default=None)


def check_review_turn():
    scope = _current_review.get()
    if scope:
        path, digest, active = scope
        try:
            if active.is_set() and read_grant(path) == digest:
                return
        except PermissionError:
            pass
    raise CodexStopped('orbita_model_permission_missing')


class ReviewCodexChatModel(ManagedCodexChatModel):
    async def _agenerate(self, *args, **kwargs):
        check_review_turn()
        return await super()._agenerate(*args, **kwargs)

    def _prepare_request(self, *args, **kwargs):
        check_review_turn()
        return super()._prepare_request(*args, **kwargs)


class ScopedReviewRole(NativeEngineeringRole):
    def __init__(self, bundle, grant_path, grant_digest):
        config = worker_config(bundle)
        config.models[0].use = 'tools.orbita_review_provider:ReviewCodexChatModel'
        super().__init__(bundle, bundle/'profiles/activation.json', config)
        self.grant_path = grant_path
        self.grant_digest = grant_digest

    def execute(self, role, skill, context, tools):
        if not valid_invocation(role, skill, context, tools):
            raise PermissionError('orbita_model_permission_missing')
        active = Event()
        active.set()
        token = _current_review.set((self.grant_path, self.grant_digest, active))
        try:
            check_review_turn()
            return super().execute(role, skill, context, tools)
        finally:
            active.clear()
            _current_review.reset(token)
