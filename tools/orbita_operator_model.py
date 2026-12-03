"""Use the managed subscription provider, checking the pilot grant on every model turn."""
import os
from pathlib import Path

from setupaiv2_deerflow.codex import CodexStopped, ManagedCodexChatModel

from tools.cycle_recovery import fingerprint
from tools.orbita_operator import granted_packet
from tools.orbita_pilot_worker import PilotStop
from tools.select_issue import Diagnostic


def check_model_grant():
    try:
        packet = granted_packet(Path('/operator'), os.environ['SETUPAIV2_OPERATOR_RUN'])
        if fingerprint(packet) != os.environ['SETUPAIV2_OPERATOR_PACKET']:
            raise PilotStop('operator_launch_changed')
    except (PilotStop, Diagnostic, OSError, KeyError, TypeError, ValueError):
        raise CodexStopped('orbita_model_permission_missing') from None


class PilotCodexChatModel(ManagedCodexChatModel):
    async def _agenerate(self, *args, **kwargs):
        check_model_grant()
        return await super()._agenerate(*args, **kwargs)

    def _prepare_request(self, *args, **kwargs):
        # Upstream builds the inference request after managed credential renewal.
        check_model_grant()
        return super()._prepare_request(*args, **kwargs)
