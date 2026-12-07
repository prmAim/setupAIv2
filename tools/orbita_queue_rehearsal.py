"""Shared durable packet binding for isolated queue rehearsals."""
from pathlib import Path

from tools.cycle_recovery import Recovery, fingerprint
from tools.orbita_operator_packet import validate
from tools.orbita_operator_queue import ScopeStop


def bind_rehearsal(root, packet):
    validate(packet)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    journal = Recovery(root / 'rehearsal.sqlite')
    run = packet['tasks'][0]['run']
    digest = fingerprint(packet)
    if journal.progress(run + ':stop') is not None:
        raise ScopeStop('queue_rehearsal_binding_changed')
    if journal.initial_progress(run, dict(packet=digest)) != dict(packet=digest):
        journal.initial_progress(run + ':stop', dict(reason='queue_rehearsal_binding_changed'))
        raise ScopeStop('queue_rehearsal_binding_changed')
    return root, journal, run, digest
