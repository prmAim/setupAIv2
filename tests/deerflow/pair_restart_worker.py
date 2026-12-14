"""Process fault injector; only external services and clock are replaced.

The receiver wrapper observes the real durable receiver, never replaces delivery.
Service state and request counts live outside the controller's SQLite journal.
"""
import json
import os
from pathlib import Path
import tempfile

import pytest

from pair_cli_fixture import cli_fixture
from test_orbita_pair_handoff import unchanged_pair
from test_orbita_pair_it import approve
from test_orbita_pair_evidence import reports_for
from test_orbita_pair_second_evidence import measurement_document
from tools.cycle_recovery import fingerprint
from tools.orbita_pair_admission import read_sources


def worker(root, fault='', phase='after', now=100, domain='pair-test'):
    from tools import cycle_closeout_https, orbita_pilot_worker as clock
    from tools.orbita_pair_handoff import PairReceiver
    service_file = root / 'services.json'
    saved = json.loads(service_file.read_text()) if service_file.exists() else None
    with pytest.MonkeyPatch.context() as pins:
        local = Path(tempfile.gettempdir())
        packet, ports, first, second, runners, _, records = unchanged_pair(local, pins, first_changed=True)
        state = root / 'controller.sqlite'
        ports.replacements = {20: 'class Changed {}\n', 21: 'class Fixture {}\n'}
        for remote in (first, second):
            remote.comments.clear()
            remote.effects.clear()
            remote.issue.update(state='open', state_reason=None)
        packet['source_digest'] = fingerprint(read_sources(packet, ports.github))
        ports.permission()['packet'] = fingerprint(packet)
        runners.clear()
        ports.http_calls.clear()
        counts = {}
        documents = {'it-grant.json': None, 'it-review.json': None, 'evidence.json': None}
        if saved:
            for remote, data in zip((first, second), saved['remotes'], strict=True):
                remote.issue, remote.comments, remote.effects = data['issue'], data['comments'], data['effects']
            ports.first_published.update(saved['publication'])
            counts, documents = saved['requests'], saved['documents']
            # The synthetic CI service follows its persisted main, independently
            # of what the controller believes happened.
            original = ports.completion.request
            def completion(method, path, payload=None):
                answer = original(method, path, payload)
                if '/actions/runs' in path:
                    rows = answer.get('workflow_runs', [answer])
                    for row in rows:
                        row['head_sha'] = ports.first_published['main']
                return answer
            ports.completion.request = completion
        invoke, write, _ = cli_fixture(local, pins, packet, ports, state)
        for name, value in documents.items():
            write(name, value)
        pins.setattr(clock, '_now', lambda: now)
        pins.setattr(clock, '_clock_id', lambda: domain)
        if fault == 'fresh-grant':
            previous = documents['it-grant.json']
            approve(packet, previous, records, start=now, end=now + 300)
            assert previous != records['grant']
            for name in ('grant', 'review'):
                documents[f'it-{name}.json'] = records[name]
                write(f'it-{name}.json', records[name])
        if fault == 'supervisor':
            from tools.cycle_recovery import Recovery
            from tools.orbita_queue_window import QueueWindow
            try:
                QueueWindow(Recovery(state), packet, packet['tasks'][0]['run'],
                            repository=packet['repository']).stop('pilot_deadline_exceeded')
            except clock.PilotStop:
                pass
        if fault in ('binding', 'legacy'):
            from tools.cycle_recovery import Recovery
            from tools.orbita_queue_window import QueueWindow
            recovery = Recovery(state)
            if fault == 'binding':
                key = 'queue-admission:' + packet['tasks'][0]['run'] + ':binding'
                recovery.progress(key, dict(packet='f' * 64, permission='f' * 64))
            else:
                from tools.orbita_operator_packet import packet_for
                old = packet_for(packet['operator_commit'], packet['runtime_image'],
                                 packet['tasks'][0]['run'], packet['engine_images'])
                QueueWindow(recovery, old, old['tasks'][0]['run'], repository=old['repository']).start()

        def persist(result=None):
            data = dict(remotes=[dict(issue=r.issue, comments=r.comments, effects=r.effects)
                                 for r in (first, second)], publication=ports.first_published,
                        requests=counts, documents=documents,
                        result=result if result is not None else (saved or {}).get('result'))
            service_file.write_text(json.dumps(data))

        def boundary(name, call):
            nonlocal now
            counts[name] = counts.get(name, 0) + 1
            persist()
            if fault == name and phase == 'before':
                os._exit(19)
            answer = call()
            if fault == 'rollback' and name == 'it':
                now = 200
            if fault == 'rollback' and name == 'pr':
                os._exit(19)
            if fault == 'wait21' and name == 'close':
                now = 5000
            persist()
            if fault == name and phase == 'after':
                os._exit(19)
            return answer

        transport = cycle_closeout_https._request
        def request(token, method, path, payload=None):
            nonlocal now
            if fault == 'late21' and first.issue['state'] == 'closed' and '/git/commits/' in path:
                now = 6000
            name = None
            if method == 'POST' and '/comments' in path:
                name = 'claim' if payload['body'].startswith('<!-- setupai:claim') else 'comment'
            elif method == 'PATCH' and '/issues/' in path:
                name = 'close'
            elif method == 'POST' and path.endswith('/pulls'):
                name = 'pr'
            elif method == 'PUT' and path.endswith('/merge'):
                name = 'merge'
            call = lambda: transport(token, method, path, payload)
            return boundary(name, call) if name else call()
        pins.setattr(cycle_closeout_https, '_request', request)
        deliver = PairReceiver.deliver
        pins.setattr(PairReceiver, 'deliver', lambda receiver, operation, task:
                     boundary('dispatch', lambda: deliver(receiver, operation, task)))
        runner = ports.it.runner
        pins.setattr('tools.verify_orbita_postgres.run_reviewed',
                     lambda *args, **kwargs: boundary('it', lambda: runner(*args, **kwargs)))

        def put(name, value):
            documents[name] = value
            write(name, value)
            persist()

        for _ in range(8):
            code, result = invoke()
            persist(result)
            if result['status'] == 'waiting_it':
                if fault == 'wait' or fault in ('wait21', 'late21') and result['candidate']['claim']['number'] == 21:
                    break
                approve(packet, result['it'], records, start=now, end=min(now + 3600, 10900))
                prefix = '21-' if result['candidate']['claim']['number'] == 21 else ''
                put(prefix + 'it-grant.json', records['grant'])
                put(prefix + 'it-review.json', records['review'])
                if fault == 'grant-ready':
                    break
            elif result['status'] == 'partial':
                second_task = result['candidate']['claim']['number'] == 21
                put('21-evidence.json' if second_task else 'evidence.json',
                    measurement_document(result) if second_task else reports_for(result))
            else:
                break
        print(json.dumps(dict(code=code, result=result, requests=counts,
                              effects=[first.effects, second.effects], publication=ports.first_published['effects'])))
