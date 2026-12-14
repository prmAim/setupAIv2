"""Production operator admission with external transports replaced; no live IO."""
from contextlib import redirect_stdout
from io import StringIO
import json
import copy
from hashlib import sha256
from types import SimpleNamespace
from pathlib import Path
import tempfile
import subprocess
import sys
import os
import unittest
from unittest.mock import patch

from tools import orbita_operator as operator
from tools import orbita_operator_packet as packets
from tools.cycle_recovery import Recovery, fingerprint
from test_orbita_queue_packet import fixture_packet
from test_selection import timeline, application


class Services:
    def __init__(self):
        old = fixture_packet()
        self.rows = {t['issue']: dict(number=t['issue'], node_id=t['node_id'],
            repository_url='https://api.github.com/repos/prmAim/orbita', state='open',
            user=dict(id=old['owner'], type='User'), body=f'Fixture #{t["issue"]}',
            labels=[dict(name='ready-for-agent', node_id='ready')], assignees=[],
            issue_dependencies_summary=dict(total_blocked_by=0, blocked_by=0)) for t in old['tasks']}
        self.comments = {20: [], 21: []}
        self.blockers = {20: [], 21: []}
        self.calls = []
        self.clock = 100
        self.boot = 'fixture-boot'
        self.main = dict(sha=old['initial_revision'], commit=dict(tree=dict(sha=old['initial_tree'])))
        self.packet = old
        from tools.orbita_pair_admission import read_sources
        sources = read_sources(old, self.github)
        self.packet = packets.pair_packet_for(old, source_digest=fingerprint(sources),
            body_hashes=[sha256(self.rows[n]['body'].encode()).hexdigest() for n in (20, 21)])
        self.grant = dict(schema=1, authorized=True, owner=old['owner'], packet=fingerprint(self.packet),
            clock=self.boot, starts_at=100, expires_at=10900, revoked=False)
        self.calls.clear()

    def github(self, args):
        self.calls.append(args)
        if args[0] == 'graphql':
            number = int(args[-1].split('=')[1])
            return timeline(number, [[application(self.packet['owner'], 'ready')]])
        path = args[-1].split('?')[0]
        if path == 'repos/prmAim/orbita':
            return dict(id=self.packet['repository_id'], full_name='prmAim/orbita')
        if path.endswith('/commits/main'):
            return self.main
        number = int(path.split('/')[4])
        if path.endswith('/comments'):
            return [self.comments[number]]
        if path.endswith('/blocked_by'):
            return [self.blockers[number]]
        return self.rows[number]

    def ports(self):
        return SimpleNamespace(github=self.github, permission=lambda: self.grant,
            identity=lambda: {k: self.packet[k] for k in
                ('operator_commit', 'runtime_image', 'skills_bundle', 'runner_image', 'engine_image', 'engine_images')})


class PairAdmissionTests(unittest.TestCase):
    def test_malformed_pair_window_preserves_terminal_refusal(self):
        services = Services()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.invoke(services, root)
            run = services.packet['tasks'][0]['run']
            Recovery(root / 'state.sqlite').progress('queue-window:' + run, [])
            code, result = self.invoke(services, root)
            self.assertEqual((code, result['status']), (1, 'stopped'))
            self.assertIsNone(result['pair']['audit']['pair_remaining_seconds'])
            self.assertEqual(self.invoke(services, root), (code, result))

    def test_concurrent_refusal_cannot_be_overwritten_by_ready(self):
        from tools.orbita_pair_admission import launch_pair
        services = Services()
        github = services.github
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = []
            def interleaved(args):
                if not nested:
                    nested.append(launch_pair(services.packet, root / 'state.sqlite'))
                return github(args)
            services.github = interleaved
            code, result = self.invoke(services, root)
            self.assertEqual(code, 1)
            self.assertEqual(result, nested[0])
            saved = Recovery(root / 'state.sqlite').progress('queue-admission:' + services.packet['tasks'][0]['run'])
            self.assertEqual(saved, nested[0]['pair']['results'][0])

    def test_permission_observation_cannot_change_by_reference(self):
        services = Services()
        github = services.github
        services.grant['expires_at'] = 200
        def changed(args):
            services.grant['expires_at'] = 1000
            return github(args)
        services.github = changed
        with tempfile.TemporaryDirectory() as tmp:
            code, result = self.invoke(services, Path(tmp))
            self.assertEqual((code, result.get('reason')), (1, 'queue_admission_binding_changed'))

    def test_new_process_resumes_original_deadline_and_persisted_stop(self):
        script = ('from test_orbita_pair_admission import Services, PairAdmissionTests; '
                  'from pathlib import Path; import sys, json; '
                  's=Services(); s.clock=int(sys.argv[2]); '
                  'print(json.dumps(PairAdmissionTests().invoke(s, Path(sys.argv[1]))))')
        with tempfile.TemporaryDirectory() as tmp:
            outputs = []
            for tick in (100, 5499, 5500, 5501):
                run = subprocess.run([sys.executable, '-c', script, tmp, str(tick)],
                    capture_output=True, text=True, check=True, timeout=30,
                    env=os.environ | {'PYTHONPATH': os.pathsep.join((str(Path.cwd()), str(Path.cwd() / 'tests')))})
                outputs.append(json.loads(run.stdout))
            self.assertEqual(outputs[1][1]['context']['remaining_seconds'], 1)
            self.assertEqual(outputs[2][1]['reason'], 'pilot_deadline_exceeded')
            self.assertEqual(outputs[2], outputs[3])

    def test_each_packet_leaf_is_bound_to_validation_or_permission(self):
        def leaves(value, path=()):
            if isinstance(value, dict):
                for key, child in value.items():
                    yield from leaves(child, path + (key,))
            elif isinstance(value, list):
                for key, child in enumerate(value):
                    yield from leaves(child, path + (key,))
            else:
                yield path, value
        services = Services()
        original = copy.deepcopy(services.packet)
        for path, value in leaves(original):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                services.packet = copy.deepcopy(original)
                cursor = services.packet
                for key in path[:-1]:
                    cursor = cursor[key]
                cursor[path[-1]] = (not value if type(value) is bool else value + 1
                                    if type(value) is int else 'substituted')
                services.calls.clear()
                code, result = self.invoke(services, Path(tmp))
                self.assertEqual((code, result['status']), (1, 'stopped'))
                self.assertEqual(services.calls, [])

    def test_grant_binding_revocation_and_expiry_stop_before_github(self):
        for change in (dict(authorized=False), dict(revoked=True), dict(owner=1),
                       dict(packet='f' * 64), dict(expires_at=100), dict(starts_at=101),
                       dict(clock='other'), dict(expires_at=float('nan'))):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                services = Services()
                services.grant.update(change)
                code, result = self.invoke(services, Path(tmp))
                self.assertEqual((code, result['status']), (1, 'stopped'))
                self.assertEqual(services.calls, [])
                services.grant.update(authorized=True, revoked=False, starts_at=100, expires_at=10900)
                self.assertEqual(self.invoke(services, Path(tmp)), (code, result))

    def test_fresh_sources_reject_drift_on_resume(self):
        changes = [lambda s: s.main.update(sha='e' * 40),
            lambda s: s.rows[20].update(body='changed'),
            lambda s: s.comments[20].append(dict(body='new operator comment')),
            lambda s: s.rows[20].update(assignees=[dict(id=1)]),
            lambda s: s.rows[20].update(labels=[]),
            lambda s: s.blockers[20].append(s.rows[21])]
        for change in changes:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                services = Services()
                self.assertEqual(self.invoke(services, Path(tmp))[0], 0)
                services.calls.clear()
                change(services)
                code, result = self.invoke(services, Path(tmp))
                self.assertEqual((code, result['status']), (1, 'stopped'))
                self.assertGreater(len(services.calls), 0)

    def test_task_deadline_is_not_renewed_by_entry_or_restart(self):
        services = Services()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.invoke(services, root)[0], 0)
            services.clock = 5499
            code, result = self.invoke(services, root)
            self.assertEqual((code, result['context']['remaining_seconds']), (0, 1))
            services.clock = 5500
            code, result = self.invoke(services, root)
            self.assertEqual((code, result['reason']), (1, 'pilot_deadline_exceeded'))

    def test_legacy_journal_is_not_reinterpreted_or_modified(self):
        from tools.orbita_queue_window import QueueWindow
        services = Services()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recovery = Recovery(root / 'state.sqlite')
            with patch('tools.orbita_pilot_worker._now', return_value=100), \
                    patch('tools.orbita_pilot_worker._clock_id', return_value=services.boot):
                old = fixture_packet()
                window = QueueWindow(recovery, old, old['tasks'][0]['run'], repository=old['repository'])
                window.start()
                original = recovery.progress(window.key)
                code, result = self.invoke(services, root)
                self.assertEqual((code, result['reason']), (1, 'queue_admission_legacy_state'))
                self.assertEqual(recovery.progress(window.key), original)
                self.assertIsNone(recovery.progress(window.key + ':stop'))
                self.assertEqual(window.remaining(), 3600)

    def test_expected_predecessor_blocks_execution_but_not_pair_admission(self):
        services = Services()
        services.blockers[21] = [services.rows[20]]
        services.rows[21]['issue_dependencies_summary'] = dict(total_blocked_by=1, blocked_by=1)
        from tools.orbita_pair_admission import read_sources
        services.packet['source_digest'] = fingerprint(read_sources(services.packet, services.github))
        services.grant['packet'] = fingerprint(services.packet)
        with tempfile.TemporaryDirectory() as tmp:
            code, result = self.invoke(services, Path(tmp))
            self.assertEqual((code, result['status']), (0, 'ready'))

    def invoke(self, services, root):
        path = root / 'packet.json'
        path.write_text(json.dumps(dict(packet=services.packet, digest=fingerprint(services.packet))))
        with patch('tools.orbita_pilot_worker._now', lambda: services.clock), \
                patch('tools.orbita_pilot_worker._clock_id', lambda: services.boot), \
                redirect_stdout(StringIO()) as out:
            code = operator.main(['queue-packet', 'launch', '--packet', str(path),
                '--state', str(root / 'state.sqlite')], pair_ports=services.ports())
        return code, json.loads(out.getvalue())

    def test_valid_admission_returns_bound_context_and_closed_later_stages(self):
        services = Services()
        with tempfile.TemporaryDirectory() as tmp:
            code, result = self.invoke(services, Path(tmp))
            self.assertEqual(code, 0)
            self.assertEqual(result['status'], 'ready')
            self.assertEqual(result['context']['packet'], fingerprint(services.packet))
            self.assertEqual(result['context']['remaining_seconds'], 5400)
            self.assertEqual(result['context']['closed_stages'], ['claim', 'model', 'it', 'publication', 'handoff'])
            self.assertTrue(all(a[0] == 'graphql' or a[:2] == ['--method', 'GET'] for a in services.calls))

    def test_missing_permission_is_durable_before_any_transport(self):
        old = fixture_packet()
        packet = packets.pair_packet_for(old, source_digest='c' * 64)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'packet.json'
            path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
            with redirect_stdout(StringIO()) as out:
                code = operator.main(['queue-packet', 'launch', '--packet', str(path),
                                      '--state', str(root / 'state.sqlite')])
            result = json.loads(out.getvalue())
            self.assertEqual((code, result['reason']), (1, 'queue_launch_permission_missing'))
            saved = Recovery(root / 'state.sqlite').progress('queue-admission:' + packet['tasks'][0]['run'])
            self.assertEqual(saved['reason'], result['reason'])
            self.assertEqual(saved['packet'], fingerprint(packet))
