"""Offline DeerFlow + issue-30 publisher crash acceptance, inside pinned image.

Only loopback HTTP is used. The service counts POSTs separately from PRs.
The publisher's GitHub transport is replaced; its publication algorithm is real.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
from urllib.error import URLError
from urllib.request import urlopen, Request

from tools.cycle_recovery import Recovery
from tools.cycle_publication import publish_cycle
from tools.draft import Draft, Profile
from tools.draft_github import GitHubDrafts
from tools.project_gate import tree_id
from tools.verify_deerflow_resume import initial_progress, require

RUN = 'a' * 32
BASE = 'b' * 40
HEAD = 'c' * 40
IMAGE = 'sha256:' + 'd' * 64
SOURCE = b'def result(): return 1\n'
EDIT = b'def result(): return 2\n'
FILES = {'solution.py': SOURCE, 'tests/__init__.py': b'',
         'tests/test_solution.py': b'import unittest\nfrom solution import result\nclass Test(unittest.TestCase):\n def test_result(self): self.assertEqual(result(), 2)\n'}
GOAL = dict(repository='fixture/orbita', issue_number=1, revision='fixture-v1',
            goal='Return two', constraints=['offline', 'one editable source'],
            criteria=['result() equals 2', 'project tests pass'], decisions=['DeerFlow'])


def profile():
    return Profile('fixture/orbita', 'main', BASE, 'solution.py', sha256(SOURCE).hexdigest(),
                   IMAGE, b'', b'', tree_id(FILES), (('-m', 'unittest', 'tests.test_solution'),),
                   tuple((k, sha256(v).hexdigest()) for k, v in FILES.items() if k != 'solution.py'))


@contextmanager
def service(ambiguous=False):
    state = {'posts': 0, 'prs': [], 'ref': None}
    tree = tree_id(FILES | {'solution.py': EDIT})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = self.path
            if path.startswith('/git/matching-refs/heads/'):
                branch = path.split('/heads/', 1)[1]
                sha = BASE if branch == 'main' else state['ref']
                self.respond([] if sha is None else [dict(ref='refs/heads/' + branch,
                                                          object=dict(type='commit', sha=sha))])
            elif path.startswith('/git/commits/'):
                sha = path.rsplit('/', 1)[1]
                self.respond(dict(sha=sha, tree=dict(sha=tree if sha == HEAD else tree_id(FILES)),
                                  parents=[dict(sha=BASE)], committer=dict(date='2026-01-01T00:00:00Z')))
            elif path.startswith('/git/trees/'):
                from hashlib import sha1
                self.respond(dict(sha=tree_id(FILES), truncated=False, tree=[dict(path='solution.py',
                    type='blob', mode='100644', sha=sha1(b'blob %d\0' % len(SOURCE) + SOURCE).hexdigest())]))
            elif path.startswith('/pulls?'):
                self.respond(state['prs'])
            else:
                self.send_error(404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path == '/git/trees':
                self.respond(dict(sha=tree))
            elif self.path == '/git/commits':
                self.respond(dict(sha=HEAD, tree=dict(sha=tree), parents=[dict(sha=BASE)]))
            elif self.path == '/git/refs':
                state['ref'] = body['sha']
                self.respond({})
            elif self.path == '/pulls':
                state['posts'] += 1
                if not ambiguous:
                    state['prs'].append(dict(number=7, state='open', draft=True,
                        head=dict(repo=dict(full_name='fixture/orbita'), ref=body['head'], sha=HEAD),
                        base=dict(repo=dict(full_name='fixture/orbita'), ref='main')))
                # Persisted service effect, response never reaches the client.
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
            else:
                self.send_error(404)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def worker(root, endpoint, phase, ambiguous):
    from deerflow.agents.factory import create_deerflow_agent
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import Command, interrupt
    from tools.deerflow_cycle_state import CycleState

    store = Recovery(root / 'recovery.sqlite')
    p = profile()
    clean = root / ('work-' + phase)
    if phase == 'pause':
        store.save(RUN, GOAL, FILES, {'status': 'pending'}, 'publish')
    package = store.restore(RUN, clean)
    os.chdir(clean)

    class Remote(GitHubDrafts):
        def _request(self, path, body=None):
            request = Request(endpoint + '/' + path, data=None if body is None else json.dumps(body).encode(),
                              headers={'Content-Type': 'application/json'})
            try:
                with urlopen(request, timeout=5) as response:
                    return json.load(response)
            except (OSError, URLError):
                if phase == 'crash' and path == 'pulls':
                    os._exit(75)
                raise ConnectionError from None

    def gate(policy, edit):
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in (FILES | {'solution.py': edit}).items():
                path = Path(tmp) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            result = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'tests.test_solution'],
                                    cwd=tmp, capture_output=True, timeout=10)
        require(result.returncode == 0, 'fixture tests failed')
        # Explicit synthetic gate identity; no claim of Docker runner acceptance here.
        return dict(commands=list(map(list, p.commands)), edit_sha256=sha256(edit).hexdigest(),
                    tree=tree_id(FILES | {'solution.py': edit}), baseline=p.project_tree,
                    protected=dict(p.protected), inspected_image=p.image, image=p.image,
                    status='passed', container='e' * 64, exit=0, duration_ms=0)

    claim = dict(repo=p.repo, number=1, owner='fixture', claim_id='fixture-claim', run_id=RUN)
    def recheck(*args):
        files = {k: (clean / k).read_bytes() for k in FILES}
        require(store.validate(RUN, package['goal'], files), 'goal or tree changed')

    def propose(files, task):
        require(phase == 'crash' and task == GOAL, 'proposal repeated or goal lost')
        return {'solution.py': EDIT}

    draft = Draft(p, clean, propose, gate, Remote(p, clean, None), root / 'draft.sqlite')

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return 'synthetic-publication'
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='offline complete'))])

    class Publication(AgentMiddleware):
        state_schema = CycleState
        def before_model(self, state, runtime):
            interrupt('offline publication boundary')
            require(state['cycle']['goal'] == GOAL['goal'], 'checkpoint goal lost')
            require(state['cycle']['goal_digest'] == package['goal_digest'], 'goal revision lost')
            cycle = publish_cycle(state['cycle'], store, draft, claim, package['goal'], recheck)
            return {'cycle': cycle}

    config = {'configurable': {'thread_id': RUN}}
    with SqliteSaver.from_conn_string(str(root / 'checkpoints.sqlite')) as saver:
        agent = create_deerflow_agent(Model(), tools=[], middleware=[Publication()],
                                     state_schema=CycleState, checkpointer=saver)
        if phase == 'pause':
            cycle = initial_progress('orbita') | dict(goal=GOAL['goal'], next_action='publish',
                goal_digest=package['goal_digest'], recovery_run=RUN)
            agent.invoke({'messages': [], 'cycle': cycle}, config)
            os._exit(73)
        if phase in ('crash', 'resume'):
            agent.invoke(Command(resume=True), config)
            os._exit(74)
        state = agent.get_state(config)
        cycle = state.values['cycle']
        require(not state.next, 'checkpoint incomplete')
        report = cycle['external_effects'][0]
        require(report['status'] == ('write_unconfirmed' if ambiguous else 'draft'), 'incorrect recovery')
        require(cycle['next_action'] == ('stop' if ambiguous else 'review'), 'next action lost')
        require(report['run_id'] == RUN and report['number'] == 1, 'operation identity changed')
        if not ambiguous:
            require(report['pr'] == 'https://github.com/fixture/orbita/pull/7', 'PR link lost')
            restored = store.restore(RUN + ':tested', root / 'restored-tested')
            require((root / 'restored-tested/solution.py').read_bytes() == EDIT, 'edit lost')
            require(restored['goal'] == GOAL and restored['evidence']['status'] == 'passed', 'tested package lost')
        (root / 'result.json').write_text(json.dumps(cycle, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', choices=['pause', 'crash', 'resume', 'verify'])
    parser.add_argument('--root', type=Path)
    parser.add_argument('--endpoint')
    parser.add_argument('--ambiguous', action='store_true')
    args = parser.parse_args()
    if args.worker:
        worker(args.root, args.endpoint, args.worker, args.ambiguous)
        return
    results = []
    for ambiguous in (False, True):
        with tempfile.TemporaryDirectory() as tmp, service(ambiguous) as (endpoint, state):
            for phase, code in [('pause', 73), ('crash', 75), ('resume', 74), ('verify', 0)]:
                result = subprocess.run([sys.executable, '-B', '-m', 'tools.verify_cycle_publication',
                    '--worker', phase, '--root', tmp, '--endpoint', endpoint,
                    *(['--ambiguous'] if ambiguous else [])], capture_output=True, text=True, timeout=60)
                require(result.returncode == code, f'{phase}: {result.returncode}: {result.stderr[-5000:]}')
            require(state['posts'] == 1, 'duplicate creation request')
            require(len(state['prs']) == (0 if ambiguous else 1), 'incorrect PR count')
            results.append(dict(scenario='ambiguous' if ambiguous else 'lost_response',
                                creation_posts=state['posts'], created_prs=len(state['prs']),
                                cycle=json.loads((Path(tmp) / 'result.json').read_text())))
    print(json.dumps(dict(status='passed', runtime='DeerFlow embedded', scenarios=results,
                          live_calls=0, gate='synthetic identity; real fixture unittest'), indent=2))


if __name__ == '__main__':
    main()
