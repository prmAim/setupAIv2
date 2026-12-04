"""Run the operator's CLI parser/composition inside the existing offline GitHub scenario."""
import base64
from dataclasses import asdict
import json
from pathlib import Path
from unittest.mock import AsyncMock

from test_profile_cycle import RUN, MERGE
from tools import orbita_operator as operator
from tools.cycle_recovery import Recovery, fingerprint
from tools.deerflow_skills import bundle_digest
from tools.draft_orbita import PATHS
from tools.orbita_pilot_worker import PilotWindow


def use_operator_command(tmp_path, cycle, fixture, remote, tested, git_request, closeout, monkeypatch):
    project = cycle.project
    profile = project.draft.profile
    root = tmp_path / 'operator'
    state = tmp_path / 'state'
    root.mkdir()
    state.mkdir()
    token = tmp_path / 'credential'
    token.write_text('fixture')
    monkeypatch.setattr(operator, 'GITHUB_TOKEN_PATH', token)
    monkeypatch.setattr(operator, 'PROFILE', profile)
    monkeypatch.setattr(operator, 'CI_WATCHER_TREE', tested)
    (root/'base.json').write_text(json.dumps(dict(modes=project.file_modes,
        files={p:base64.b64encode(v).decode() for p,v in project.baseline.items()})))
    (root/'issue.md').write_bytes(b'')
    packet = dict(repository=profile.repo, issue_number=64, criteria=project.target['criteria'], owner=cycle.owner, repository_id=7001, issue_node_id='issue-64',
        skills_bundle=bundle_digest(Path('/bundle')), body_digest=fingerprint(''),
        main_ci={'10':'.github/workflows/ci.yml','11':'.github/workflows/java.yml'})
    monkeypatch.setattr(operator,'granted_packet',lambda *args:packet)
    monkeypatch.setattr('setupaiv2_deerflow.auth.inspect_auth',AsyncMock())
    monkeypatch.setenv('SETUPAIV2_OPERATOR_PACKET', fingerprint(packet))
    cycle.recovery = Recovery(state/'window.sqlite')
    window = PilotWindow(cycle.recovery, RUN)
    window.start()
    monkeypatch.setenv('SETUPAIV2_ORBITA_WORKER',window.worker)
    date = '2026-12-03T00:00:00Z'
    candidate = operator.Candidate(project.baseline,project.file_modes,cycle.recovery,RUN,date)
    fixture.snapshot = candidate.snapshot
    fixture.write_args = dict(watcher='new',verification_tests='new')
    prefix = 'repos/prmAim/orbita/'

    def request(token, method, path, payload=None):
        if ((path == 'graphql' and 'owner' not in payload['variables']) or
                path.endswith('/merge') or '/check-runs?' in path or '/rules/branches/' in path):
            from tools.orbita_pr_gate import _request
            return _request(token,method,path,payload)
        if path == 'graphql':
            return remote.github(['graphql'])[0]
        if path == prefix+'git/commits/'+profile.revision:
            return dict(sha=profile.revision,tree=dict(sha=profile.project_tree),committer=dict(date=date))
        if path == prefix+'git/commits/'+MERGE:
            return dict(sha=MERGE,tree=dict(sha=tested))
        if path.startswith(prefix+'actions/'):
            return project.ci.request(path)
        if path == prefix+'issues/64/comments' and method=='POST' and '<!-- setupai:claim' in payload['body']:
            return remote.post(profile.repo,64,payload['body'])
        if path == 'user' or path.startswith(prefix+'issues/64/comments?') or path==prefix+'issues/64':
            return closeout(token,method,path,payload)
        if path==prefix+'issues/64/comments' or path==prefix+'git/ref/heads/main' and remote.merged:
            return closeout(token,method,path,payload)
        if path==prefix+'git/ref/heads/main':
            return cycle.github(['--method','GET',path])
        if path.startswith((prefix+'git/',prefix+'pulls')):
            return git_request(path[len(prefix):],payload)
        if path.startswith(prefix+'issues?'):
            raise AssertionError('A packet-bound worker must never select from the night queue')
        if '&page=' in path:
            return remote.github(['--method','GET',path.rsplit('&page=',1)[0]])[0]
        return cycle.github(['--method','GET',path])
    monkeypatch.setattr('tools.cycle_closeout_https._request',request)

    def reply():
        files = candidate.files()
        tree = candidate.snapshot()['tree']
        if 'owner_tree' in packet:
            fixture.owner_broker_trees.append(tree)
        edits = None if files == project.baseline else json.loads(profile.pack(project.baseline,files,project.file_modes,tree))
        deadline = window.runner_deadline()
        req = dict(run=RUN,tree=tree,edits=edits,deadline=asdict(deadline))
        reports = project.check.broker(tree,edits,deadline=deadline)
        return dict(binding=fingerprint(req),reports=reports)
    monkeypatch.setattr(operator,'message',reply)
    def run(run_id, *, task):
        operator.main(['worker','--root',str(root),'--state',str(state),'--run',run_id])
        return cycle.recovery.progress('profile:'+run_id)
    monkeypatch.setattr(cycle,'run',run)

    def continue_with_owner_tree():
        from tools import orbita_owner_window as owner
        from tools import orbita_operator_recovery as resume
        store = cycle.recovery
        # Seed the same terminal shape as the stopped pilot, after a real fixture
        # claim/plan/RED. The real stopped-history fingerprint is tested in WSL.
        key = 'profile:' + RUN
        stopped = store.progress(key) | dict(engineering_checkpoint=store.progress('engineering:' + RUN),
                                             next_action='stop', stop_reason='phase_unconfirmed')
        store.progress(key, stopped)
        packet.update(owner_tree=tested, issue_claimed=True, new_window=True, max_repairs=0)
        monkeypatch.setenv('SETUPAIV2_OPERATOR_PACKET', fingerprint(packet))
        monkeypatch.setattr(owner, 'RUN', RUN)
        monkeypatch.setattr(owner, 'STOPPED_PROFILE', fingerprint(stopped))
        monkeypatch.setattr(resume, 'CLAIM_ID', stopped['claim']['claim_id'])
        store.progress('operator-launch:' + RUN, 'fixture')
        store.progress('owner-window:' + RUN, dict(binding='fixture', packet=fingerprint(packet)))
        candidate.key = 'owner-edits:' + RUN
        fixture.owner_broker_trees = []
        store.progress(candidate.key, {p: fixture.candidate[p].decode() for p in PATHS})
        remote.head = candidate.snapshot()['head']
    return continue_with_owner_tree
