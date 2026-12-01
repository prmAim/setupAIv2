"""Host broker for offline native profile acceptance with a real isolated runner.

The controller container receives no Docker socket or credentials. Only bounded
fixture gate requests cross stdin/stdout; the existing host broker creates the
separate non-root, mount-free runner. No services or live model are contacted.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid

from tools.verify_deerflow_resume import require


def worker(root):
    from unittest.mock import patch
    from test_profile_cycle import fixture_cycle
    from tools.verify_profile_cycle import worker as profile_worker

    def assemble(*args, **kwargs):
        cycle, fixture, remote = fixture_cycle(*args, **kwargs)
        def broker(cli, bootstrap, payload, expected):
            with (root / 'audit.jsonl').open('a') as stream:
                stream.write(json.dumps('runner') + '\n')
            print(json.dumps(dict(broker=dict(bootstrap=bootstrap,
                payload=base64.b64encode(payload).decode(), expected=base64.b64encode(expected).decode()))), flush=True)
            return json.loads(sys.stdin.readline())
        fixture.broker = broker
        return cycle, fixture, remote

    with patch('test_profile_cycle.fixture_cycle', side_effect=assemble):
        profile_worker(root, 'none')


def host(image):
    from tools.docker_gate import isolated
    repo = Path(__file__).resolve().parents[1]
    cli = Path(shutil.which('docker') or '')
    require(cli.is_absolute(), 'Docker CLI missing')
    name = 'setupai-profile-probe-' + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix='profile-runner-') as folder:
        root = Path(folder)
        marker = 'fixture-secret-' + uuid.uuid4().hex
        (root / 'secret.marker').write_text(marker)
        (root / 'foreign.marker').write_text('fixture-foreign-' + uuid.uuid4().hex)
        args = [str(cli), 'run', '--rm', '-i', '--name', name, '--pull', 'never',
            '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--pids-limit', '128', '--memory', '1g', '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m',
            '--env', 'PYTHONPATH=/probe:/tests:/opt/setupaiv2-runtime', '--env', 'DEER_FLOW_HOME=/tmp/deerflow']
        if os.name == 'posix':
            # Keep the host's private temporary directory mode; match its owner.
            args += ['--user', f'{os.getuid()}:{os.getgid()}']
        for source, target, readonly in [(repo / 'tools', '/probe/tools', True),
                (repo / 'tests/deerflow', '/tests', True),
                (repo / 'infra/deerflow/engineering-skills', '/bundle', True), (root, '/state', False)]:
            args += ['--mount', f'type=bind,source={source},target={target}' + (',readonly' if readonly else '')]
        args += ['--entrypoint', '/app/backend/.venv/bin/python', image, '-B', '-m',
                 'tools.verify_profile_runner', '--worker', '--root', '/state/profile']
        # No marker values are transmitted to model context or candidate payload.
        prelude = ("import os,pathlib\nassert os.getuid() == 65534\n"
            "assert not any(pathlib.Path(p).exists() for p in "
            "('/state/secret.marker','/state/foreign.marker','/state/profile/controller.sqlite','/var/run/docker.sock'))\n"
            "assert not any(k in os.environ for k in ('GH_TOKEN','TokenGitHub','OPENAI_API_KEY'))\n")
        reports, runner_reports = [], []
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True)
            lines = queue.Queue()
            def read():
                while True:
                    line = process.stdout.readline(4 * 1024 * 1024)
                    lines.put(line)
                    if not line:
                        return
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            try:
                while True:
                    line = lines.get(timeout=180)
                    if not line:
                        break
                    require(marker not in line and len(line) < 4 * 1024 * 1024, 'unbounded or private worker output')
                    message = json.loads(line)
                    if 'broker' in message:
                        request = message['broker']
                        from tools.project_gate import BOOT
                        require(request['bootstrap'] == BOOT, 'unexpected fixture bootstrap')
                        payload = base64.b64decode(request['payload'], validate=True)
                        expected = base64.b64decode(request['expected'], validate=True)
                        require(len(payload) <= 3 * 1024 * 1024 and expected == b'passed\n', 'invalid gate request')
                        report = isolated(cli, prelude + BOOT, payload, expected)
                        require(report is not None, 'isolated runner unavailable')
                        runner_reports.append(report)
                        process.stdin.write(json.dumps(report) + '\n')
                        process.stdin.flush()
                    else:
                        reports.append(message)
                process.wait(timeout=10)
                errors.seek(0)
                stderr = errors.read(65536).decode(errors='replace')
                require(marker not in stderr, 'marker leaked to diagnostics')
                require(process.returncode == 0, 'profile worker failed: ' + stderr[-3000:])
            finally:
                process.kill()
                process.wait()
                subprocess.run([str(cli), 'rm', '-f', name], capture_output=True, timeout=15)
                reader.join(timeout=5)
        require(len(reports) == 1 and reports[0]['status'] == 'passed', 'missing profile result')
        require([r['status'] for r in runner_reports] == ['failed', 'passed'], 'red/green not observed')
        return dict(status='passed', controller=reports[0], runners=runner_reports,
                    controller_has_docker_socket=False, runner_mounts=False,
                    secret_and_foreign_markers_unavailable=True, live_model_calls=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--root', type=Path)
    parser.add_argument('--image')
    args = parser.parse_args()
    if args.worker:
        require(args.root is not None, 'worker root required')
        worker(args.root)
    else:
        image = args.image or json.loads((Path(__file__).resolve().parents[1]
            / '.scratch/deerflow-codex/image.json').read_text())['image']
        print(json.dumps(host(image)))


if __name__ == '__main__':
    main()
