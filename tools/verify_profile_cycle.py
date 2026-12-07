"""Offline profile acceptance workers; synthetic model and fixture remotes only."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid

from tools.cycle_recovery import Recovery, canonical
from tools.verify_deerflow_resume import require


def core_fingerprint():
    return sha256(canonical({path.name: sha256(path.read_bytes()).hexdigest()
        for path in sorted(Path(__file__).parent.glob('*.py'))}).encode()).hexdigest()


def read_fixture_journal(path):
    """Read persisted fixture state and requests without creating a database."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        row = db.execute('SELECT payload FROM state WHERE id=1').fetchone()
        remote = json.loads(row[0]) if row else {}
        requests = dict(Counter(row[0] for row in db.execute('SELECT kind FROM requests')))
    return remote, requests


def persistent_remote(fixture, path, crash, **configuration):
    from test_profile_cycle import Remote

    class PersistentRemote(Remote):
        fields = ('comments', 'prs', 'refs', 'receipts', 'merged', 'followup', 'deliveries', 'issue', 'effects',
                  'merge_sha', 'head', 'prepared')

        def __init__(self):
            super().__init__(fixture, **configuration)
            self.prepared = False
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, payload TEXT)')
                db.execute('CREATE TABLE IF NOT EXISTS requests (kind TEXT)')
                row = db.execute('SELECT payload FROM state WHERE id=1').fetchone()
                if row:
                    self.__dict__.update(json.loads(row[0]))

        def effect(self, kind, action):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('INSERT INTO requests VALUES (?)', (kind,))
            result = action()
            with closing(sqlite3.connect(path)) as db, db:
                payload = {name: getattr(self, name) for name in self.fields}
                db.execute('INSERT INTO state VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                           (canonical(payload),))
            if kind == crash:
                os._exit(81)
            return result

        def post(self, *args):
            return self.effect('claim', lambda: super(PersistentRemote, self).post(*args))

        def prepare(self, *args, **kwargs):
            def action():
                head = super(PersistentRemote, self).prepare(*args, **kwargs)
                if not self.prepared:
                    self.effects.append('prepare')
                    self.prepared = True
                return head
            return self.effect('prepare', action)

        def create_ref(self, *args):
            return self.effect('ref', lambda: super(PersistentRemote, self).create_ref(*args))

        def create_draft(self, *args, **kwargs):
            return self.effect('pr', lambda: super(PersistentRemote, self).create_draft(*args, **kwargs))

        def merge(self, *args):
            return self.effect('merge', lambda: super(PersistentRemote, self).merge(*args))

        def apply(self, kind, *args):
            return self.effect(kind, lambda: super(PersistentRemote, self).apply(kind, *args))

        def deliver(self, *args):
            return self.effect('dispatch', lambda: super(PersistentRemote, self).deliver(*args))

        def counts(self):
            _, requests = read_fixture_journal(path)
            return dict(requests=requests, effects=dict(Counter(self.effects)))

    return PersistentRemote()


CHECKPOINTS = {
    'plan': 'role:plan:0', 'red': 'check:0', 'implementation': 'role:implement:0',
    'green': 'check:1', 'pr_description': 'role:pr:0',
}
SCENARIOS = ('admission', 'claim', 'claim_checkpoint', 'plan', 'red', 'implementation',
             'green', 'review', 'pr_description', 'prepare', 'ref', 'pr', 'publication', 'merge',
             'main_ci', 'comment', 'close', 'readback', 'assignment', 'dispatch',
             'complete', 'native_complete', 'claim_intent', 'plan_intent', 'implementation_effect')
UNKNOWN = dict(claim_intent='claim_unconfirmed', plan_intent='phase_unconfirmed',
               implementation_effect='phase_unconfirmed')


def invoke_native(cycle, fixture, root, run, payload=None):
    """Shared native checkpoint boundary for offline profile workers."""
    from unittest.mock import patch
    from langchain_core.language_models import BaseChatModel
    from langgraph.checkpoint.sqlite import SqliteSaver
    from tools.profile_cycle import profile_agent

    class NeverModel(BaseChatModel):
        @property
        def _llm_type(self):
            return 'offline-profile-lead'

        def _generate(self, *args, **kwargs):
            raise AssertionError('lead inference forbidden')

    config = dict(configurable=dict(thread_id=run))
    with patch('deerflow.subagents.executor.create_chat_model', return_value=fixture.model), \
            patch('tools.project_gate.isolated', side_effect=fixture.broker), \
            SqliteSaver.from_conn_string(str(root / 'native.sqlite')) as saver:
        agent = profile_agent(cycle, NeverModel(), saver)
        previous = agent.get_state(config)
        result = agent.invoke(None if previous.next else dict(
            messages=[dict(role='user', content='offline fixture')], cycle=dict(run_id=run, **(payload or {}))), config)
    return result


def worker(root, crash, expected_stop=None):
    from test_profile_cycle import fixture_cycle, RUN

    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    for previous in root.glob('assembly-*'):
        require(previous.resolve().is_relative_to(root) and previous.is_dir(), 'unsafe fixture workspace')
        shutil.rmtree(previous)
    assembly = root / ('assembly-' + uuid.uuid4().hex)
    assembly.mkdir()
    cycle, fixture, _ = fixture_cycle(assembly, audit_path=root / 'audit.jsonl',
        after_write=(lambda: os._exit(81)) if crash == 'implementation_effect' else None)
    remote = persistent_remote(fixture, root / 'remote.sqlite', crash)
    if crash in ('assignment', 'dispatch'):
        remote.followup = True
    class CrashRecovery(Recovery):
        def progress(self, run, update=None):
            result = super().progress(run, update)
            if update is not None:
                records = update.get('records', {})
                completed = lambda key: records.get(key, {}).get('status') == 'completed'
                reached = (crash in CHECKPOINTS and completed(CHECKPOINTS[crash])
                    or crash == 'plan_intent' and records.get('role:plan:0', {}).get('status') == 'started'
                    or crash == 'admission' and 'binding' in update and run.startswith('profile:')
                    or crash == 'claim_checkpoint' and 'claim' in update
                    or crash == 'review' and all(completed('role:' + axis + ':0')
                        for axis in ('review-standards', 'review-spec'))
                    or crash == 'publication' and 'publication' in update
                    or crash == 'main_ci' and update.get('main_ci', {}).get('status') == 'success'
                    or crash == 'readback' and update.get('next_action') == 'closeout_confirmed'
                    or crash == 'complete' and run.startswith('profile:') and update.get('next_action') == 'no_work')
                if reached:
                    os._exit(81)
            return result

        def next_task(self, *args, **kwargs):
            result = super().next_task(*args, **kwargs)
            if crash == 'assignment':
                os._exit(81)
            return result
    cycle.recovery = CrashRecovery(root / 'controller.sqlite')
    for name in ('claims', 'execution'):
        (root / name).mkdir(exist_ok=True)
    cycle.claim_state, cycle.execution_state = root / 'claims', root / 'execution'
    cycle.github, cycle.post = remote.github, remote.post
    if crash == 'claim_intent':
        cycle.post = lambda *args: os._exit(81)
    project = cycle.project
    project.workspace = assembly / 'work'
    shutil.rmtree(project.workspace)
    project.draft.journal = root / 'draft.sqlite'
    project.draft.publisher = remote
    project.review, project.remote = remote.review, remote
    project.issue_remote, project.receiver = remote, remote
    from tools.cycle_ci import MainCI
    project.ci = MainCI('fixture/orbita', {10: '.github/workflows/ci.yml'}, remote.ci)

    result = invoke_native(cycle, fixture, root, RUN)
    if crash == 'native_complete':
        os._exit(81)
    counts = remote.counts()
    audit_path = root / 'audit.jsonl'
    audit = Counter(json.loads(line) for line in audit_path.read_text().splitlines()) if audit_path.exists() else Counter()
    if expected_stop:
        require(result['cycle']['next_action'] == 'stop' and result['cycle']['stop_reason'] == expected_stop,
                'unknown effect not stopped: ' + str(result['cycle'].get('stop_reason')))
        require(counts['requests'] == counts['effects'] and set(counts['effects']) <= {'claim'},
                'effect after uncertain intent')
        print(json.dumps(dict(status='passed', stopped=expected_stop, core=core_fingerprint(), audit=dict(audit), **counts)))
        return
    require(result['cycle']['next_action'] == ('dispatched' if remote.followup else 'no_work'),
            str(result['cycle'].get('stop_reason')))
    expected = dict.fromkeys(('claim', 'prepare', 'ref', 'pr', 'merge', 'comment', 'close'), 1)
    if remote.followup:
        expected['dispatch'] = 1
    require(counts['effects'] == expected and all(counts['requests'][kind] == count
        for kind, count in expected.items() if kind != 'prepare')
        and counts['requests']['prepare'] in (1, 2), 'duplicate effects: ' + str(counts))
    require(audit == Counter({'runner': 2, 'write': 1, 'read': 2, 'model:plan': 1,
        'model:implement': 2, 'model:review-standards': 2, 'model:review-spec': 2,
        'model:pr': 1}), 'confirmed calls repeated: ' + str(audit))
    saved = cycle.recovery.progress('profile:' + RUN)
    roles = [{key: artifact[key] for key in ('role', 'skill', 'skill_digest', 'head')}
             for artifact in saved['engineering']['artifacts']]
    print(json.dumps(dict(status='passed', fresh_workspace=True, audit=dict(audit),
        core=core_fingerprint(), runtime=dict(python=sys.version.split()[0], langchain=version('langchain')),
        binding=saved['binding'], claim=saved['claim'], expected=saved['expected'],
        merge=saved['completion']['merge_commit'], roles=roles, **counts)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--root', type=Path)
    parser.add_argument('--crash', default='none')
    parser.add_argument('--expected-stop')
    parser.add_argument('--scenario', choices=SCENARIOS)
    args = parser.parse_args()
    if args.worker:
        require(args.root is not None, 'worker root required')
        worker(args.root, args.crash, args.expected_stop)
        return
    reports = []
    with tempfile.TemporaryDirectory(prefix='profile-matrix-') as folder:
        scenarios = [args.scenario] if args.scenario else SCENARIOS
        for crash in scenarios:
            root = Path(folder) / crash
            previous = None
            for phase, expected in [(crash, 81), ('none', 0), ('none', 0)]:
                result = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_profile_cycle',
                    '--worker', '--root', str(root), '--crash', phase,
                    *(['--expected-stop', UNKNOWN[crash]] if crash in UNKNOWN else [])],
                    capture_output=True, text=True, timeout=120)
                require(result.returncode == expected,
                        f'{crash}/{phase}: {result.returncode}; {result.stderr[-3000:]} {result.stdout[-1000:]}')
                if expected == 0:
                    current = json.loads(result.stdout)
                    require(previous is None or current == previous, 'resume changed confirmed result')
                    previous = current
            report = json.loads(result.stdout)
            require(not reports or reports[0]['core'] == report['core'], 'core changed during acceptance')
            reports.append(dict(scenario=crash, **report))
            print(json.dumps(dict(scenario=crash, status='passed')), flush=True)
    print(json.dumps(dict(status='passed', processes=len(scenarios) * 3, scenarios=reports, live_calls=0)))


if __name__ == '__main__':
    main()
