"""WSL controller for the explicitly granted, single-destination Orbita PR #65 review."""
import argparse
from contextlib import contextmanager
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import tempfile
import threading
import time
import uuid

from tools.orbita_operator_launch import AUTH_VOLUME, bind
from tools.orbita_operator_recovery import RUN
from tools.orbita_review_worker import REVIEW_LEDGER_DIR, container_args, validated_grant


@contextmanager
def provider_socket(allowed):
    """Forward opaque TLS streams for one authorized role; the worker cannot choose the upstream address."""
    if not allowed():
        raise PermissionError('orbita_model_permission_missing')
    with tempfile.TemporaryDirectory(prefix='orbita-route-') as temp, socket.socket(socket.AF_UNIX) as listener:
        directory = Path(temp)
        listener.bind(str(directory/'provider.sock'))
        listener.listen(1)
        listener.settimeout(0.25)
        stopped = threading.Event()

        def transfer(client):
            with socket.create_connection(('chatgpt.com', 443), timeout=5) as remote:
                client.settimeout(5)
                while not stopped.is_set() and allowed():
                    ready, _, _ = select.select([client, remote], [], [], 0.25)
                    for source in ready:
                        data = source.recv(65536)
                        if not data or stopped.is_set() or not allowed():
                            return
                        (remote if source is client else client).sendall(data)

        def serve():
            try:
                while not stopped.is_set() and allowed():
                    try:
                        client, _ = listener.accept()
                    except TimeoutError:
                        continue
                    with client:
                        if not stopped.is_set() and allowed():
                            transfer(client)
            except (OSError, ValueError):
                # Closing the stream makes the worker record an uncertain result.
                return

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield directory
        finally:
            stopped.set()
            thread.join(timeout=6)


def run_granted_review(root, grant_dir, revision, *, stopping=None):
    run_dir = Path.home()/'setupai-orbita64'/RUN
    path = grant_dir/'approval.json'
    with container_args(root, grant_dir, run_dir/REVIEW_LEDGER_DIR, revision,
                        claim_state=run_dir/'state') as worker:
        grant = validated_grant(path, revision=revision)
        def allowed():
            return not (stopping and stopping.is_set()) and validated_grant(path, revision=revision) == grant
        with tempfile.TemporaryDirectory(prefix='orbita-docker-config-') as config:
            docker = ['docker','--host','unix:///var/run/docker.sock','--config',config]
            return _run_worker(docker, grant, allowed, worker)


def _run_worker(docker, grant, allowed, worker):
    def remaining():
        seconds = grant['expires'] - time.time()
        if seconds <= 0 or not allowed():
            raise PermissionError('orbita_model_permission_missing')
        return min(30, seconds)

    volume = subprocess.check_output([*docker,'volume','inspect','--format','{{.Name}}',AUTH_VOLUME],
                                     text=True, timeout=remaining()).strip()
    if volume != AUTH_VOLUME:
        raise ValueError('review_auth_volume_unconfirmed')
    with provider_socket(allowed) as directory:
        mounts = ['--mount',bind(directory,'/review-route'),'--mount',
                  f'type=volume,source={AUTH_VOLUME},target=/run/codex,readonly,volume-nocopy']
        options = [option for option in worker if option != '--rm']
        identity = uuid.uuid4().hex
        name = 'setupai-review-' + identity
        label = 'setupai.review=' + identity
        cid = None
        attached = None
        try:
            candidate = subprocess.check_output([*docker,'create','--name',name,'--label',label,*mounts,*options],
                                                timeout=remaining(), text=True).strip()
            if not re.fullmatch('[0-9a-f]{64}', candidate):
                raise ValueError('review_worker_identity_unconfirmed')
            cid = candidate
            remaining()
            attached = subprocess.Popen([*docker,'start','-a',cid])
            while True:
                try:
                    return attached.wait(timeout=min(0.5, remaining()))
                except subprocess.TimeoutExpired:
                    continue
        finally:
            try:
                if cid is None:
                    # A lost create reply may still have created a stopped container.
                    cid = subprocess.check_output([*docker,'ps','-aq','--no-trunc','--filter','label='+label,
                                                   '--filter','name=^/'+name+'$'],text=True,timeout=15).strip()
                if cid:
                    if not re.fullmatch('[0-9a-f]{64}', cid):
                        raise ValueError('review_cleanup_identity_unconfirmed')
                    subprocess.run([*docker,'rm','-f',cid], check=True, stdout=subprocess.DEVNULL, timeout=30)
            finally:
                if attached is not None and attached.poll() is None:
                    attached.kill()
                    attached.wait(timeout=5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--grant-dir', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    raise SystemExit(run_granted_review(args.input, args.grant_dir, args.revision, stopping=stopping))
