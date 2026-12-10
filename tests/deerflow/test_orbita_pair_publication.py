"""Changed task through the normal entry, replacing only external transports."""
from types import SimpleNamespace
import pytest

from test_orbita_pair_closeout import closeout_fixture
from tools.orbita_pair_admission import launch_task as launch_pair
from tools.cycle_recovery import completion_ready
from tools.draft_github import draft_commit_id


def publication_fixture(tmp_path, monkeypatch, *, previous=None):
    packet, ports, remote, runners, state, calls, runs = closeout_fixture(
        tmp_path, monkeypatch, changed=True, previous=previous)
    return publication_ports(packet, ports, remote, state, calls, runs, previous=previous)


def publication_ports(packet, ports, remote, state, calls, runs, *, previous=None, number=20, baseline=None, base=None):
    from tools.cycle_recovery import Recovery
    candidate = Recovery(state).progress('queue-it-wait:' + packet['tasks'][number - 20]['run'])['candidate']
    run, head, tree = packet['tasks'][number - 20]['run'], candidate['head'], candidate['tree']
    base = base or packet['initial_revision']
    baseline = baseline or ports.candidate['baseline']
    from tools.project_gate import tree_id
    base_tree = tree_id(baseline, ports.candidate['modes'])
    merge_sha = ('e' if number == 20 else 'd') * 40
    branch = 'setupai/' + str(number) + '-' + run
    repo = packet['repository']
    prefix = 'repos/' + repo + '/'
    observed = dict(main=base, main_tree=base_tree, ref=None, prs=[], effects=[],
                    draft=True, merged=False, review=True, ci=True, actor=packet['owner'])
    if previous is not None:
        import json
        observed.update(json.loads((previous / 'publication.json').read_text()))
        for row in runs:
            row['head_sha'] = observed['main']
    original = ports.github
    def github(args):
        if args[-1].endswith('/commits/main'):
            return dict(sha=observed['main'], commit=dict(tree=dict(sha=observed['main_tree'])))
        if args[-1].endswith('/git/ref/heads/main'):
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=observed['main']))
        return original(args)
    ports.github = github
    completion = ports.completion.request
    def complete(method, path, payload=None):
        if path.endswith('/git/ref/heads/main'):
            return github(['--method', 'GET', path])
        return completion(method, path, payload)
    ports.completion.request = complete
    def graph():
        return dict(data=dict(repository=dict(nameWithOwner=repo, viewerPermission='WRITE', pullRequest=dict(
            id='PR_fixture', number=201, state='MERGED' if observed['merged'] else 'OPEN',
            isDraft=observed['draft'], reviewDecision=None, mergeable='MERGEABLE', mergeStateStatus='CLEAN',
            headRefName=branch, headRefOid=head, baseRefName='main', baseRefOid=observed['main'],
            headRepository=dict(nameWithOwner=repo), author=dict(databaseId=packet['owner']),
            commits=dict(nodes=[dict(commit=dict(oid=head, tree=dict(oid=tree)))]),
            reviewThreads=dict(nodes=[], pageInfo=dict(hasNextPage=False)),
            mergedBy=dict(databaseId=observed['actor']),
            mergeCommit=dict(oid=merge_sha, tree=dict(oid=tree),
                             parents=dict(nodes=[dict(oid=base), dict(oid=head)])) if observed['merged'] else None))))
    def request(method, path, payload=None):
        calls.append((method, path, payload))
        if path == 'graphql':
            if 'markPullRequestReady' in payload['query']:
                observed['draft'] = False
                observed['effects'].append('ready')
                return dict(data=dict(markPullRequestReadyForReview=dict(pullRequest=dict(id='PR_fixture', isDraft=False))))
            return graph()
        route = path.removeprefix(prefix)
        if route.startswith('git/matching-refs/heads/'):
            name = route.removeprefix('git/matching-refs/heads/')
            sha = observed['main'] if name == 'main' else observed['ref']
            return [dict(ref='refs/heads/' + name, object=dict(type='commit', sha=sha))] if sha else []
        if route.startswith('git/commits/'):
            sha = route.rsplit('/', 1)[1]
            return dict(sha=sha, tree=dict(sha=base_tree if sha == base else tree),
                parents=[] if sha == base else [dict(sha=base)], committer=dict(date=ports.candidate['parent_date']))
        if route == 'git/trees':
            assert payload['base_tree'] == base_tree
            from tools.project_gate import tree_id
            files = baseline | {r['path']: r['content'].encode() for r in payload['tree']}
            assert tree_id(files, ports.candidate['modes']) == tree
            return dict(sha=tree)
        if route == 'git/commits':
            commit_head = draft_commit_id(base, tree, run, payload['committer']['date'])
            return dict(sha=commit_head, tree=dict(sha=tree), parents=[dict(sha=base)])
        if route == 'git/refs':
            assert payload == dict(ref='refs/heads/' + branch, sha=head)
            observed['ref'] = head
            observed['effects'].append('ref')
            return {}
        if route.startswith('pulls?'):
            return observed['prs']
        if route == 'pulls':
            assert payload['head'] == branch and payload['base'] == 'main' and payload['draft'] is True
            observed['prs'].append(dict(head=dict(repo=dict(full_name=repo), ref=branch, sha=head),
                base=dict(repo=dict(full_name=repo), ref='main'), state='open', draft=True, number=201, body=payload['body']))
            observed['effects'].append('pr')
            return observed['prs'][0]
        if route.startswith('rules/'):
            from tools.orbita_pr_gate import CHECKS
            return [dict(type='pull_request', parameters=dict(required_approving_review_count=0,
                require_last_push_approval=False, required_reviewers=[], allowed_merge_methods=['merge'])),
                dict(type='required_status_checks', parameters=dict(required_status_checks=[
                    dict(context=c, integration_id=15368) for c in CHECKS]))]
        if route.endswith('/check-runs?filter=latest&per_page=100'):
            rows = [dict(name=n, head_sha=head, app=dict(id=15368), status='completed' if observed['ci'] else 'in_progress',
                conclusion='success' if observed['ci'] else None, check_suite=dict(id=i))
                for i, names in ((1, ['checks', 'scope / scope']), (2, ['verify', 'scope / scope'])) for n in names]
            return dict(total_count=4, check_runs=rows)
        if route == 'pulls/201/merge':
            assert method == 'PUT' and payload == dict(sha=head, merge_method='merge')
            observed.update(merged=True, main=merge_sha, main_tree=tree)
            for r in runs:
                r['head_sha'] = merge_sha
            observed['effects'].append('merge')
            return dict(merged=True, sha=merge_sha)
        raise AssertionError((method, path, payload))
    ports.publication = SimpleNamespace(request=request)
    ports.published_review = lambda context: dict(approved=observed['review'], head=context['head'],
        findings=[] if observed['review'] else ['Synthetic finding'])
    return packet, ports, remote, state, observed, runs


def test_changed_task_publishes_reviews_merges_and_closes_once(tmp_path, monkeypatch):
    packet, ports, remote, state, observed, runs = publication_fixture(tmp_path, monkeypatch)
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    assert completion_ready(result['completion'])
    assert result['completion']['outcome'] == 'merged'
    assert result['completion']['merge_commit'] == 'e' * 40
    assert 'verified_main' not in result['completion']
    assert observed['effects'] == ['ref', 'pr', 'ready', 'merge']
    assert remote.effects == ['claim', 'comment', 'close']
    assert launch_pair(packet, state, ports=ports) == result


def test_changed_candidate_reaches_journaled_publisher(tmp_path, monkeypatch):
    packet, ports, remote, _, state, _, _ = closeout_fixture(tmp_path, monkeypatch, changed=True)
    requests = []
    def request(method, path, payload=None):
        requests.append((method, path))
        raise ConnectionError('synthetic unavailable publisher')
    ports.publication = SimpleNamespace(request=request)
    result = launch_pair(packet, state, ports=ports)
    assert requests, result
    assert result['status'] == 'stopped', result
    assert remote.effects == ['claim']


@pytest.mark.parametrize('damage', ['findings', 'pending-ci', 'head', 'base', 'owner', 'tree', 'foreign-merge', 'revoked'])
def test_merge_requires_current_review_identity_and_permission(tmp_path, monkeypatch, damage):
    packet, ports, remote, state, observed, _ = publication_fixture(tmp_path, monkeypatch)
    original = ports.publication.request
    if damage == 'findings':
        observed['review'] = False
    if damage == 'pending-ci':
        observed['ci'] = False
    def request(method, path, payload=None):
        answer = original(method, path, payload)
        if path == 'graphql' and 'pullRequest' in answer.get('data', {}).get('repository', {}):
            pr = answer['data']['repository']['pullRequest']
            if damage in ('head', 'base'):
                pr['headRefOid' if damage == 'head' else 'baseRefOid'] = 'f' * 40
            elif damage == 'owner':
                pr['author']['databaseId'] = 999
            elif damage == 'tree':
                pr['commits']['nodes'][0]['commit']['tree']['oid'] = 'f' * 40
            elif damage == 'foreign-merge':
                pr.update(state='MERGED', mergedBy=dict(databaseId=packet['owner']),
                    mergeCommit=dict(oid='e' * 40, tree=dict(oid=pr['commits']['nodes'][0]['commit']['tree']['oid']),
                        parents=dict(nodes=[dict(oid=packet['initial_revision']), dict(oid=pr['headRefOid'])])))
            elif damage == 'revoked':
                ports.permission()['revoked'] = True
        return answer
    ports.publication.request = request
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] in ('stopped', 'waiting_review'), result
    assert 'merge' not in observed['effects']
    assert remote.effects == ['claim']


@pytest.mark.parametrize('lost', ['pr', 'merge'])
def test_lost_publication_response_does_not_repeat_write(tmp_path, monkeypatch, lost):
    packet, ports, remote, state, observed, _ = publication_fixture(tmp_path, monkeypatch)
    original = ports.publication.request
    def request(method, path, payload=None):
        answer = original(method, path, payload)
        if method == ('POST' if lost == 'pr' else 'PUT') and path.endswith('/pulls' if lost == 'pr' else '/merge'):
            raise ConnectionError('synthetic lost response')
        return answer
    ports.publication.request = request
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'completed', result
    assert observed['effects'] == ['ref', 'pr', 'ready', 'merge']
    assert remote.effects == ['claim', 'comment', 'close']


@pytest.mark.parametrize('damage', ['commit-response', 'parent-date'])
def test_wrong_prepared_head_stops_before_ref_or_pr(tmp_path, monkeypatch, damage):
    packet, ports, remote, state, observed, _ = publication_fixture(tmp_path, monkeypatch)
    original = ports.publication.request
    def request(method, path, payload=None):
        if method == 'POST' and path.endswith('/git/refs'):
            observed['effects'].append('wrong-ref-attempt')
            raise ConnectionError('unexpected ref')
        answer = original(method, path, payload)
        if damage == 'parent-date' and method == 'GET' and path.endswith('/git/commits/' + packet['initial_revision']):
            return answer | dict(committer=dict(date='2026-12-06T00:00:00Z'))
        return answer | dict(sha='f' * 40) if damage == 'commit-response' and method == 'POST' and path.endswith('/git/commits') else answer
    ports.publication.request = request
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert observed['effects'] == []
    assert remote.effects == ['claim']


def test_default_cli_includes_scoped_publication_transport(tmp_path, monkeypatch):
    import base64
    import json
    import contextlib
    import io
    from tools import orbita_pair_runtime as runtime, orbita_operator
    from tools.cycle_recovery import Recovery, fingerprint
    from test_orbita_pair_it import approve
    packet, ports, remote, state, observed, _ = publication_fixture(tmp_path, monkeypatch)
    root = tmp_path / 'operator'
    root.mkdir(mode=0o700)
    records = {}
    approve(packet, Recovery(state).progress('queue-it-wait:' + packet['tasks'][0]['run'])['it'], records)
    documents = {'approval.json': ports.permission(), 'runtime.json': ports.identity(),
        'candidate.json': dict(packet=fingerprint(packet), goal=ports.candidate['goal'],
            parent_date=ports.candidate['parent_date'], corrections=[]),
        'base.json': dict(files={p: base64.b64encode(b).decode() for p, b in ports.candidate['baseline'].items()},
            modes=ports.candidate['modes']), 'it-grant.json': records['grant'], 'it-review.json': records['review'],
        'evidence.json': ports.evidence.read()}
    for name, document in documents.items():
        (root / name).write_text(json.dumps(document))
    (root / 'issue.md').write_text('')
    (root / 'token').write_text('fixture-token')
    for path in root.iterdir():
        path.chmod(0o600)
    monkeypatch.setattr(runtime, 'ROOT', root)
    monkeypatch.setattr(runtime, 'TOKEN_PATH', root / 'token')
    monkeypatch.setenv('SETUPAIV2_QUEUE_OPERATOR_COMMIT', packet['operator_commit'])
    monkeypatch.setenv('SETUPAIV2_QUEUE_RUNTIME_IMAGE', packet['runtime_image'])
    def transport(token, method, path, payload=None):
        assert token == 'fixture-token'
        if path == 'user':
            return dict(type='User', id=packet['owner'])
        if '/issues?state=' in path:
            return []  # This stage fixture intentionally has no next task.
        if path == 'graphql' and ('repository(owner:' in payload['query'] or 'markPullRequestReady' in payload['query']):
            return ports.publication.request(method, path, payload)
        if any(s in path for s in ('/pulls', '/git/matching-refs', '/git/commits', '/git/trees', '/git/refs', '/rules/', '/check-runs')):
            return ports.publication.request(method, path, payload)
        return ports.completion.request(method, path, payload)
    monkeypatch.setattr('tools.cycle_closeout_https._request', transport)
    packet_file = tmp_path / 'packet.json'
    packet_file.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))))
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = orbita_operator.main(['queue-packet', 'launch', '--packet', str(packet_file), '--state', str(state)])
    result = json.loads(output.getvalue())
    assert code == 1 and result['status'] == 'stopped', result
    assert result['reason'] == 'queue_empty'
    assert observed['effects'] == ['ref', 'pr', 'ready', 'merge']
    assert remote.effects == ['claim', 'comment', 'close']


@pytest.mark.parametrize('damage', ['sha', 'missing', 'failed'])
def test_pr_ci_does_not_replace_exact_main_ci(tmp_path, monkeypatch, damage):
    packet, ports, remote, state, observed, runs = publication_fixture(tmp_path, monkeypatch)
    original = ports.publication.request
    def request(method, path, payload=None):
        answer = original(method, path, payload)
        if method == 'PUT':
            if damage == 'missing':
                runs.pop()
            else:
                runs[0].update(dict(head_sha=packet['initial_revision']) if damage == 'sha' else dict(conclusion='failure'))
        return answer
    ports.publication.request = request
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == 'stopped', result
    assert observed['effects'][-1] == 'merge' and remote.effects == ['claim']


@pytest.mark.parametrize('elapsed', [1799, 1800, 5400])
def test_ci_and_task_budgets_survive_reentry(tmp_path, monkeypatch, elapsed):
    from tools import orbita_pilot_worker as clock
    packet, ports, remote, state, observed, runs = publication_fixture(tmp_path, monkeypatch)
    observed['ci'] = False
    assert launch_pair(packet, state, ports=ports)['status'] == 'waiting_review'
    monkeypatch.setattr(clock, '_now', lambda: 100 + elapsed)
    observed['ci'] = True
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == ('completed' if elapsed == 1799 else 'stopped'), result
    assert ('merge' in observed['effects']) == (elapsed == 1799)


@pytest.mark.parametrize('main_elapsed', [899, 900])
def test_pr_and_main_share_the_same_ci_budget(tmp_path, monkeypatch, main_elapsed):
    from tools import orbita_pilot_worker as clock
    packet, ports, remote, state, observed, runs = publication_fixture(tmp_path, monkeypatch)
    observed['ci'] = False
    assert launch_pair(packet, state, ports=ports)['status'] == 'waiting_review'
    monkeypatch.setattr(clock, '_now', lambda: 1000)
    observed['ci'] = True
    for row in runs:
        row.update(status='in_progress', conclusion=None)
    assert launch_pair(packet, state, ports=ports)['status'] == 'waiting_ci'
    monkeypatch.setattr(clock, '_now', lambda: 1000 + main_elapsed)
    for row in runs:
        row.update(status='completed', conclusion='success')
    result = launch_pair(packet, state, ports=ports)
    assert result['status'] == ('completed' if main_elapsed == 899 else 'stopped'), result
    assert remote.effects == (['claim', 'comment', 'close'] if main_elapsed == 899 else ['claim'])


def publication_process(root, action):
    import json
    import os
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(dir=root) as temporary, pytest.MonkeyPatch.context() as patch:
        packet, ports, remote, state, observed, runs = publication_fixture(
            root if action == 'prepare' else Path(temporary), patch,
            previous=None if action == 'prepare' else root)
        def snapshot():
            (root / 'remote.json').write_text(json.dumps(dict(
                comments=remote.comments, effects=remote.effects, issue=remote.issue)))
            (root / 'publication.json').write_text(json.dumps(observed))
        if action == 'prepare':
            snapshot()
            (root / 'reports.json').write_text(json.dumps(ports.evidence.read()))
            return
        original = ports.publication.request
        completion = ports.completion.request
        def request(method, path, payload=None):
            answer = original(method, path, payload)
            snapshot()
            if action == 'pr' and method == 'POST' and path.endswith('/pulls') or action == 'merge' and method == 'PUT':
                os._exit(24)
            return answer
        def complete(method, path, payload=None):
            answer = completion(method, path, payload)
            snapshot()
            if action == 'comment' and method == 'POST' or action == 'close' and method == 'PATCH':
                os._exit(24)
            return answer
        ports.publication.request, ports.completion.request = request, complete
        result = launch_pair(packet, state, ports=ports)
        print(json.dumps(dict(result=result, model_calls=len(ports.http_calls),
                             publication=observed['effects'], effects=remote.effects)))


@pytest.mark.parametrize('write', ['pr', 'merge', 'comment', 'close'])
def test_new_process_recovers_confirmed_effects_once(tmp_path, write):
    import json
    import subprocess
    import sys
    command = [sys.executable, '-B', '-c',
        'from test_orbita_pair_publication import publication_process; from pathlib import Path; import sys; '
        'publication_process(Path(sys.argv[1]), sys.argv[2])', str(tmp_path)]
    def invoke(action):
        return subprocess.run(command + [action], capture_output=True, text=True, timeout=60)
    prepared = invoke('prepare')
    assert prepared.returncode == 0, prepared.stderr
    crashed = invoke(write)
    assert crashed.returncode == 24, crashed.stderr + crashed.stdout
    resumed = invoke('resume')
    assert resumed.returncode == 0, resumed.stderr
    result = json.loads(resumed.stdout)
    assert result['result']['status'] == 'completed', result
    assert completion_ready(result['result']['completion'])
    assert result['publication'] == ['ref', 'pr', 'ready', 'merge']
    assert result['effects'] == ['claim', 'comment', 'close']
    assert result['model_calls'] == (1 if write == 'pr' else 0)
