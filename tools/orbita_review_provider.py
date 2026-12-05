"""Subscription model restricted to execution of the sealed read-only review."""
import asyncio
from contextvars import ContextVar
from threading import Event

import httpx
from deerflow.models.openai_codex_provider import CodexChatModel, _CodexResponseCollector
from setupaiv2_deerflow.auth import AuthStopped, auth_home, read_credential
from setupaiv2_deerflow.codex import CodexStopped, ManagedCodexChatModel

from tools.deerflow_engineering import NativeEngineeringRole
from tools.orbita_operator import worker_config
from tools.cycle_recovery import fingerprint
from tools.orbita_pilot_worker import PilotStop
from tools.orbita_review_worker import validated_grant, valid_invocation


PROVIDER_SOCKET = '/review-route/provider.sock'
_current_review = ContextVar('orbita_exact_review', default=None)


def review_credential(expires):
    try:
        home = auth_home()
        try:
            (home/'refresh.pending').lstat()
        except FileNotFoundError:
            pass
        else:
            raise PilotStop('codex_refresh_requires_owner_recovery')
        credential = read_credential(home)
    except (AuthStopped, OSError):
        raise PilotStop('codex_auth_missing_or_invalid') from None
    if credential.expires_at <= expires + 300:
        raise PilotStop('codex_auth_window_too_short')
    return credential


def check_review_turn():
    scope = _current_review.get()
    if scope:
        path, digest, active = scope
        try:
            grant = validated_grant(path)
            if active.is_set() and fingerprint(grant) == digest:
                return grant['expires']
        except PermissionError:
            pass
    raise CodexStopped('orbita_model_permission_missing')


class ReviewCodexChatModel(ManagedCodexChatModel):
    async def _agenerate(self, *args, **kwargs):
        # The managed parent would rotate a short-lived token. This role only reads.
        credential = review_credential(check_review_turn())
        if credential.account_id != self._account_id:
            raise CodexStopped('codex_account_changed')
        model = self.model_copy()
        model._access_token = credential.access_token
        model.retry_max_attempts = 1
        try:
            async with asyncio.timeout(90):
                return await CodexChatModel._agenerate(model, *args, **kwargs)
        except TimeoutError:
            raise CodexStopped('codex_request_deadline; remote outcome unknown') from None
        except CodexStopped:
            raise
        except httpx.HTTPStatusError as exc:
            raise CodexStopped(f'codex_http_{exc.response.status_code}; no automatic replay') from None
        except Exception:
            raise CodexStopped('codex_request_stopped') from None

    async def _astream_response(self, headers, payload):
        # TLS terminates at the hostname in the URL. The Unix peer only forwards bytes.
        transport = httpx.AsyncHTTPTransport(uds=PROVIDER_SOCKET, trust_env=False)
        collector = _CodexResponseCollector()
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False) as client:
            check_review_turn()
            async with client.stream('POST', 'https://chatgpt.com/backend-api/codex/responses',
                                     headers=headers, json=payload, timeout=90) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    data = self._parse_sse_data_line(line)
                    if data and collector.feed(data):
                        break
        return collector.finish()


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
