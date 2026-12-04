"""Host: run from repo root with PYTHONPATH=. Worker: explicit pytest target inside the offline image."""
import json
from pathlib import Path

from tools.cycle_recovery import Recovery, fingerprint


def test_review_with_mounted_operator_packet(home, monkeypatch):
    import httpx
    from tools import orbita_operator as operator
    from tools.deerflow_engineering import NativeEngineeringRole
    from tools.orbita_pr_gate import review_exact_head
    from test_managed_codex import event

    monkeypatch.setattr(operator, 'CRITERIA_DIGEST', fingerprint(['fixture']))
    run = 'a' * 32
    head = 'b' * 40
    calls = []
    async def respond(client, request, **kwargs):
        assert str(request.url) == 'https://chatgpt.com/backend-api/codex/responses'
        calls.append(request.url.path)
        verdict = json.dumps(dict(approved=True, head=head, findings=[]))
        message = dict(type='message', content=[dict(type='output_text', text=verdict)])
        return httpx.Response(200, request=request, headers={'content-type':'text/event-stream'},
                              text='data: ' + json.dumps(event([message])) + '\n\n')

    monkeypatch.setattr(httpx.AsyncClient, 'send', respond)
    bundle = Path('/bundle')
    role = NativeEngineeringRole(bundle, bundle/'profiles/activation.json', operator.worker_config(bundle))
    result = review_exact_head(dict(head=head, criteria=['fixture']), Recovery(home.parent/'review.sqlite'),
                               run, lambda phase: phase == 'review', lambda: role)
    assert result['approved'] and result['head'] == head
    assert len(calls) == 1


if __name__ == '__main__':
    import subprocess
    import sys
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    from tools import orbita_operator as operator
    from tools.orbita_operator_launch import model_worker_args

    repo = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo/'tests'))
    from orbita_grant_fixture import sample_packet

    image = json.loads((repo/'.scratch/deerflow-codex/image.json').read_bytes())['image']
    revision = subprocess.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip()
    packet = json.loads(json.dumps(sample_packet() | dict(live_authorized=True, candidate_runtime_image=image,
                                                          setupai_commit=revision)))
    run = 'a' * 32
    options = ['docker','run','--rm','--network=none','--pull=never','--read-only','--cap-drop=ALL',
               '--security-opt=no-new-privileges','--pids-limit=128','--memory=1g',
               '--tmpfs=/tmp:rw,nosuid,nodev,size=256m','--env=DEER_FLOW_HOME=/tmp/deerflow',
               '--env=PYTHONPATH=/probe:/tests:/opt/setupaiv2-runtime']
    options.extend(['--mount', f'type=bind,source={repo}/tests/deerflow,target=/tests,readonly'])
    with TemporaryDirectory() as temp:
        root = Path(temp)
        for name, value in [('approval.json',dict(run=run, packet=fingerprint(packet), authorized=True)),
                            ('snapshot.json',packet),('base.json',{}),('issue.md','fixture')]:
            (root/name).write_text(json.dumps(value))
        root.chmod(0o755)
        with patch.object(operator,'CRITERIA_DIGEST',fingerprint(['fixture'])):
            with model_worker_args(root, run, packet, ['-m','pytest','/tests/orbita_review_grant_probe.py',
                                        '-q','-p','no:cacheprovider']) as (_, runtime):
                subprocess.run(options + runtime, check=True, timeout=150)
else:
    from test_managed_codex import home
