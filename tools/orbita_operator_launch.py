"""Linux host launcher. The Docker endpoint stays with the broker."""
from contextlib import ExitStack, contextmanager
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

from tools.orbita_pilot_worker import PilotStop, PilotWindow, RUN_SECONDS
from tools.cycle_recovery import Recovery, fingerprint
from tools.claim_issue import locked


AUTH_VOLUME = 'setupai-orbita64-pilot-codex-auth'
WORKER_LIMITS = ('--pull=never','--read-only','--cap-drop=ALL',
            '--security-opt=no-new-privileges','--pids-limit=128','--memory=1g','--tmpfs=/tmp:rw,nosuid,nodev,size=256m',
            '--env=CODEX_HOME=/run/codex','--env=DEER_FLOW_HOME=/tmp/deerflow',
            '--env=PYTHONPATH=/probe:/opt/setupaiv2-runtime')
WORKER_PYTHON = '/app/backend/.venv/bin/python'


def reconcile_worker(docker, name, binding, image):
    found = subprocess.check_output(docker + ['ps','-aq','--no-trunc','--filter',f'name=^/{name}$'],text=True).strip()
    if not found:
        return
    if not re.fullmatch('[0-9a-f]{64}',found):
        raise PilotStop('worker_identity_unconfirmed')
    row, = json.loads(subprocess.check_output(docker + ['container','inspect',found]))
    if (row['Id'] != found or row['Name'] != '/' + name or row['Image'] != image
            or (row['Config']['Labels'] or {}).get('setupai.orbita.pilot') != binding):
        raise PilotStop('worker_identity_unconfirmed')
    if row['State']['Status'] not in ('created','exited') or row['State']['Running']:
        raise PilotStop('prior_worker_active')
    # A racing start must fail removal. Never force-remove an earlier worker.
    subprocess.run(docker + ['rm', found], check=True, timeout=30, stdout=subprocess.DEVNULL)


def predecessor_binding(state, secret, run):
    from tools.orbita_operator import checked_packet
    old_root = state.parent / 'packet'
    previous = checked_packet(old_root, run, authorized=False) | dict(live_authorized=True)
    return fingerprint([run, previous, str(old_root), str(state), str(secret)])


def launch(args, packet):
    root, state = args.root.resolve(strict=True), args.state.resolve(strict=True)
    if sys.platform != 'linux' or not state.is_dir() or args.github_token_file is None:
        raise PilotStop('operator_host_unprepared')
    with locked(state):
        status = launch_locked(args, packet, root, state)
        if 'owner_tree' in packet:
            for interruption in (75, 76):
                if status == interruption:
                    status = launch_locked(args, packet, root, state)
        return status


def bind(path, target, writable=False):
    if not path.is_absolute() or ',' in str(path):
        raise PilotStop('invalid_mount_path')
    return f'type=bind,source={path},target={target}' + ('' if writable else ',readonly')


@contextmanager
def archived_worker_source(expected_revision, *, include_tests=False):
    repo = Path(__file__).resolve().parents[1]
    revision = subprocess.check_output(['git','-C',repo,'rev-parse','HEAD'], text=True).strip()
    if revision != expected_revision:
        raise PilotStop('operator_revision_changed')
    archive = subprocess.check_output(['git','-C',repo,'archive',revision,'tools','infra/deerflow/engineering-skills',
                                      *(['tests/deerflow'] if include_tests else [])])
    with tempfile.TemporaryDirectory(prefix='orbita-pilot-') as temp:
        source = Path(temp)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            if any(not (member.isfile() or member.isdir()) for member in tar.getmembers()):
                raise PilotStop('unexpected_operator_source')
            tar.extractall(source, filter='data')
        yield source


def queue_user(state):
    uid, gid = os.getuid(), os.getgid()
    if uid == 0 or gid == 0 or state.stat().st_uid != uid:
        raise PilotStop('queue_owner_unconfirmed')
    return f'{uid}:{gid}'


def launch_queue(args, packet, *, offline=False):
    """Host composition for the disabled pair; only fixture execution is wired."""
    from tools.orbita_operator_packet import validate, local_revision
    validate(packet)
    if packet['operator_commit'] != local_revision():
        raise PilotStop('queue_operator_revision_changed')
    if not offline:
        raise PilotStop('queue_live_disabled')
    if sys.platform != 'linux':
        raise PilotStop('operator_host_unprepared')
    if args.root.is_symlink():
        raise PilotStop('invalid_mount_path')
    args.root.mkdir(parents=True, exist_ok=True)
    state = args.root.resolve(strict=True)
    user = queue_user(state)
    if any(path.name not in ('orbita', 'fortune') or path.is_symlink() or not path.is_dir()
           for path in state.iterdir()):
        raise PilotStop('unexpected_queue_state')
    with locked(state), archived_worker_source(packet['operator_commit'], include_tests=True) as source:
        packet_path = source / 'queue-packet.json'
        packet_path.write_text(json.dumps(dict(packet=packet, digest=fingerprint(packet))), encoding='utf-8')
        docker = ['docker', '--host', 'unix:///var/run/docker.sock', '--config', str(source)]
        name = 'setupai-orbita-queue-' + packet['tasks'][0]['run']
        binding = fingerprint(['offline-queue', packet, str(state)])
        image = packet['runtime_image']
        if subprocess.check_output(docker + ['image', 'inspect', '--format', '{{.Id}}', image], text=True).strip() != image:
            raise PilotStop('operator_dependency_changed')
        reconcile_worker(docker, name, binding, image)
        worker = ['create', '--name', name, '--label', 'setupai.orbita.pilot=' + binding,
            *WORKER_LIMITS, '--network=none', '--user=' + user, '--env=HOME=/tmp',
            '--env=PYTHONPATH=/probe:/tests:/opt/setupaiv2-runtime',
            '--env=SETUPAIV2_QUEUE_OPERATOR_COMMIT=' + packet['operator_commit'],
            '--env=SETUPAIV2_QUEUE_RUNTIME_IMAGE=' + image,
            '--mount', bind(source / 'tools', '/probe/tools'),
            '--mount', bind(source / 'tests/deerflow', '/tests'),
            '--mount', bind(source / 'infra/deerflow/engineering-skills', '/bundle'),
            '--mount', bind(packet_path, '/packet.json'), '--mount', bind(state, '/state', True),
            '--entrypoint', WORKER_PYTHON, image, '-B', '-m', 'tools.orbita_operator',
            'queue-packet', {'rehearse-candidate-host': 'rehearse-candidate',
                             'rehearse-completion-host': 'rehearse-completion',
                             'rehearse-pair-host': 'rehearse-pair'}.get(getattr(args, 'action', None), 'rehearse'),
            '--packet', '/packet.json', '--root', '/state']
        if getattr(args, 'action', None) in ('rehearse-completion-host', 'rehearse-pair-host'):
            worker.extend(['--scenario', getattr(args, 'scenario', 'current')])
        if getattr(args, 'action', None) == 'rehearse-pair-host' and getattr(args, 'crash', 'none') != 'none':
            worker.extend(['--crash', getattr(args, 'crash', 'none')])
        cid = subprocess.check_output(docker + worker, text=True).strip()
        if not re.fullmatch('[0-9a-f]{64}', cid):
            raise PilotStop('worker_identity_unconfirmed')
        try:
            return subprocess.run(docker + ['start', '-a', cid],
                                  timeout=packet['limits']['total_seconds'] + 60).returncode
        finally:
            subprocess.run(docker + ['rm', '-f', cid], check=True, timeout=30, stdout=subprocess.DEVNULL)


@contextmanager
def model_worker_args(root, run, packet, worker_args):
    """The provider rechecks this operator-owned mount and both bindings on each turn."""
    from tools.orbita_operator import require_current

    if (set(p.name for p in root.iterdir()) != {'approval.json','snapshot.json','base.json','issue.md'}
            or any(not p.is_file() or p.is_symlink() for p in root.iterdir())):
        raise PilotStop('unexpected_operator_inputs')
    require_current(root, run, packet)
    with archived_worker_source(packet['setupai_commit']) as source:
        yield source, ['--mount', bind(source/'tools', '/probe/tools'),
                       '--mount', bind(source/'infra/deerflow/engineering-skills', '/bundle'),
                       '--mount', bind(root, '/operator'),
                '--env=SETUPAIV2_OPERATOR_RUN=' + run,
                '--env=SETUPAIV2_OPERATOR_PACKET=' + fingerprint(packet),
                '--entrypoint', WORKER_PYTHON, packet['candidate_runtime_image'],
                '-B', *worker_args]


def launch_locked(args, packet, root, state):
    secret = args.github_token_file.resolve(strict=True)
    if (not secret.is_file() or secret.is_relative_to(state) or root.is_relative_to(state)
            or state.is_relative_to(root) or secret.is_relative_to(root)):
        raise PilotStop('operator_mounts_overlap')
    worker_args = ['-m','tools.orbita_pilot_worker','/state/window.sqlite',args.run,
                   WORKER_PYTHON,'-B','-m','tools.orbita_operator','worker','--run',args.run]
    with model_worker_args(root, args.run, packet, worker_args) as (source, runtime):
        docker = ['docker','--host','unix:///var/run/docker.sock','--config',str(source)]
        image = packet['candidate_runtime_image']
        # The Gateway has exclusive use of its own managed-login volume.
        volume = AUTH_VOLUME
        for command, expected in [(['image','inspect','--format','{{.Id}}',image], image),
                                  (['volume','inspect','--format','{{.Name}}',volume], volume)]:
            if subprocess.check_output(docker + command, text=True).strip() != expected:
                raise PilotStop('operator_dependency_changed')
        name = 'setupai-orbita-worker-' + args.run
        binding = fingerprint([args.run, packet, str(root), str(state), str(secret)])
        recovery = Recovery(state/'window.sqlite')
        if packet.get('issue_claimed'):
            from tools import orbita_operator_recovery as resume
            prior = predecessor_binding(state, secret, args.run)
            resume.check_journal(state, packet['owner'], args.run)
            reconcile = lambda old: reconcile_worker(docker, name, old, image)
            window = PilotWindow(recovery, args.run)
            if 'owner_tree' in packet:
                from tools.orbita_owner_window import bind_owner_window
                bind_owner_window(recovery, packet, binding, reconcile, window, root, prior=prior)
            elif packet.get('implementation_budget') == 2:
                resume.bind_second_budget(recovery, args.run, binding, prior, reconcile, window=window, packet=packet)
            else:
                resume.bind_launch(recovery, args.run, binding, prior, reconcile,
                                   window=window, new_window=packet.get('new_window') is True)
        elif recovery.initial_progress('operator-launch:'+args.run,binding) != binding:
            raise PilotStop('operator_launch_changed')
        digest = fingerprint(packet)
        reconcile_worker(docker, name, binding, image)
        worker = ['create','-i','--name',name,'--label','setupai.orbita.pilot='+binding,
            *WORKER_LIMITS,
            '--mount',bind(state,'/state',True),'--mount',bind(secret,'/run/secrets/orbita-github'),
            '--mount',f'type=volume,source={volume},target=/run/codex',*runtime]
        cid = subprocess.check_output(docker + worker, text=True).strip()
        if not re.fullmatch('[0-9a-f]{64}',cid):
            raise PilotStop('worker_identity_unconfirmed')
        try:
            with ExitStack() as stack:
                reader, writer = os.pipe()
                incoming = stack.enter_context(os.fdopen(reader,'rb'))
                outgoing = stack.enter_context(os.fdopen(writer,'wb'))
                broker = subprocess.Popen([sys.executable,'-E','-s','-B','-m','tools.orbita_operator','broker',
                    '--root',root,'--run',args.run], cwd=source, stdin=incoming, stdout=subprocess.PIPE,
                    env=os.environ | {'SETUPAIV2_OPERATOR_PACKET':digest})
                incoming.close()
                try:
                    worker_status = subprocess.run(docker + ['start','-ai',cid],stdin=broker.stdout,stdout=outgoing,
                                                   timeout=RUN_SECONDS + 60).returncode
                    outgoing.close()
                    broker_status = broker.wait(timeout=90)
                    return worker_status or broker_status
                finally:
                    outgoing.close()
                    broker.stdout.close()
                    # SIGTERM unwinds the real runner/IT cleanup contexts in the broker.
                    if broker.poll() is None:
                        broker.terminate()
                        broker.wait()
        finally:
            subprocess.run(docker + ['rm','-f',cid], stdout=subprocess.DEVNULL, check=True, timeout=30)
