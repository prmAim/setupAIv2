"""Offline Orbita runner. Only a reviewed Git blob bundle enters the container.

No live publisher, credentials, working checkout, host socket or cache volumes.
Missing dependencies fail closed. Commands are fixed, not taken from Issue text.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import uuid

from tools.cycle_recovery import validate_files
from tools.orbita_pilot_worker import broker_command
from tools.project_gate import tree_id

IT_BASELINE_TREE = 'd0173d848ac41fd4967e4f9b44c9377498f5ec59'
REVIEWED_IT_TREES = frozenset((IT_BASELINE_TREE, '084b5e921bfdb339a6219ed84869f3df6837b718'))
IT_RUNNER_IMAGE = 'sha256:4b2db988d264fe94d812ab5ecc67e49b66b382fc7a3266dbc05aa606e5738fb3'

COMMANDS = (
    ('.', ('python3', '-B', 'tools/check_demo_schema.py')),
    ('.', ('python3', '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_dev_checks.py')),
    ('frontend', ('npm', 'ci', '--offline', '--ignore-scripts')),
    ('frontend', ('npm', 'run', 'typecheck')),
    ('frontend', ('npm', 'run', 'build')),
    ('backend', ('sh', 'mvnw', '--offline', '--batch-mode', '--no-transfer-progress',
                 '-Dmaven.repo.local=/tmp/.m2/repository', '-Duser.home=/tmp',
                 '-Dtest=ArchitectureTest,ArchitectureGuardTest,RepositoryBoundaryTest,DomainRulesBoundaryTest,HttpDtoContractTest',
                 'spotless:check', 'test')),
    ('backend', ('sh', 'mvnw', '--offline', '--batch-mode', '--no-transfer-progress',
                 '-Dmaven.repo.local=/tmp/.m2/repository', '-Duser.home=/tmp', 'spotless:check', 'verify')),
)

CAPITAL_TEST = 'CapitalTimingIT#completionWaitingOnAnnotationLockUsesTheCommittedPayload'
CAPITAL_COMMANDS = (('backend', (*COMMANDS[-1][1][:-2], '-Dtest=' + CAPITAL_TEST, 'test')),)
ORDERING_TREE = 'c018cc119d53e360de108fe377364bc2fa458c53'
ORDERING_TEST = 'CopyLifecycleIT#ambiguousExecutionsKeepOnlyTheirInstrumentWaitingWhileAnotherIsSentOnce'
ORDERING_COMMANDS = (('backend', (*COMMANDS[-1][1][:-2], '-Dtest=' + ORDERING_TEST, 'spotless:check', 'test')),)
CURRENCY_TREE = '050488877f665c69f6f7203ca1ab82fb2c72047d'
CI_WATCHER_TREE = '6ffc0803ef6c850cb04cdfd6d8c43af99f629ec8'
CURRENCY_COMMANDS = (('backend', (*COMMANDS[-1][1][:-2], '-Dtest=CurrencyPairCopyIT', 'spotless:check', 'test')),)


def reviewed_it_run(tree, commands):
    from tools import orbita_operator_queue as queue
    if tree == queue.TREE:
        return any(commands == ((check['cwd'], tuple(check['argv'])),)
                   for profile in queue.profiles() for check in profile['checks'])
    if tree == CI_WATCHER_TREE:
        return commands == COMMANDS
    if tree == CURRENCY_TREE:
        return commands in (CURRENCY_COMMANDS, COMMANDS, COMMANDS[-1:])
    if tree == ORDERING_TREE:
        return commands in (ORDERING_COMMANDS, COMMANDS)
    return tree in REVIEWED_IT_TREES and commands in (COMMANDS, CAPITAL_COMMANDS)

BOOT = '''import base64,json,os,pathlib,shutil,subprocess,sys,xml.etree.ElementTree as ET
bundle=json.load(sys.stdin)
root=pathlib.Path('/tmp/project'); root.mkdir()
for name,target in [('npm','.npm'),('m2','.m2')]:
 source=pathlib.Path('/opt')/name
 if not source.is_dir(): source=pathlib.Path('/opt/offline')/name
 if source.is_dir(): shutil.copytree(source,pathlib.Path('/tmp')/target)
for name,value in bundle['files'].items():
 p=root/name; p.parent.mkdir(parents=True,exist_ok=True)
 p.write_bytes(base64.b64decode(value)); p.chmod(int(bundle['modes'][name],8))
results=[]
for directory,command in bundle['commands']:
 log=root/'runner-output.log'
 try:
  with log.open('wb') as output:
   result=subprocess.run(command,cwd=root/directory,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,timeout=900 if command[-1]=='verify' else 300)
  code=result.returncode
 except subprocess.TimeoutExpired: code=124
 except OSError: code=127
 reports=[]
 missing_classes=[]
 if directory=='backend':
  folders=['surefire-reports']+(['failsafe-reports'] if command[-1]=='verify' else [])
  for folder in folders:
   paths=list((root/'backend'/'target'/folder).glob('TEST-*.xml'))
   if not paths or len(paths)>1000: code=code or 65; break
   for path in paths:
    if path.stat().st_size>4*1024*1024: code=code or 65; break
    try:
     suite=ET.parse(path).getroot()
     record=dict(name=path.name,kind=folder,**{k:int(suite.attrib.get(k,0)) for k in ('tests','failures','errors','skipped')})
     reports.append(record)
     if record['tests']<=0 or any(record[k] for k in ('failures','errors','skipped')): code=code or 65
    except (OSError,ValueError,ET.ParseError): code=code or 65
  for prefix,family in [('-Dtest=','surefire-reports'),('-Dit.test=','failsafe-reports')]:
   required={name.split('#')[0] for arg in command if arg.startswith(prefix) for name in arg[len(prefix):].split(',')}
   reported={record['name'].removeprefix('TEST-').removesuffix('.xml').rsplit('.',1)[-1] for record in reports if record['kind']==family}
   missing_classes.extend(sorted(required-reported))
  if missing_classes: code=code or 65
 tail=''
 if code and log.exists():
  with log.open('rb') as stream:
   stream.seek(max(0,log.stat().st_size-4000)); tail=stream.read(4000).decode('utf-8',errors='replace')
 results.append(dict(command=command,directory=directory,exit=code,diagnostic=tail,test_reports=reports,missing_classes=missing_classes))
 if code: break
unchanged=True
for name,value in bundle['files'].items():
 p=root/name
 try:
  if p.is_symlink() or p.read_bytes()!=base64.b64decode(value) or bool(p.stat().st_mode&0o111)!=(bundle['modes'][name]=='100755'): unchanged=False
 except OSError: unchanged=False
print(json.dumps(dict(stages=results,tracked_inputs_unchanged=unchanged,status='passed' if unchanged and len(results)==len(bundle['commands']) and all(r['exit']==0 for r in results) else 'failed')))
'''


def verify_stage(stage, directory, command):
    reports = stage['test_reports']
    if (stage['directory'] != directory or stage['command'] != list(command)
            or type(stage['exit']) is not int or stage['exit'] != 0 or stage['missing_classes'] != []):
        raise ValueError('gate stage mismatch')
    if directory != 'backend':
        return
    if (not isinstance(reports, list) or any(not isinstance(r, dict)
            or not isinstance(r.get('name'), str) for r in reports)):
        raise ValueError('invalid Maven test reports')
    families = {'surefire-reports', 'failsafe-reports'} if command[-1] == 'verify' else {'surefire-reports'}
    if {r['kind'] for r in reports} != families:
        raise ValueError('missing Maven reports')
    for record in reports:
        if (not all(type(record[k]) is int for k in ('tests', 'errors', 'failures', 'skipped'))
                or record['tests'] <= 0 or any(record[k] for k in ('errors', 'failures', 'skipped'))):
            raise ValueError('Maven tests did not pass')
    for prefix, kind, reason in (('-Dtest=', 'surefire-reports', 'missing required architecture tests'),
                                 ('-Dit.test=', 'failsafe-reports', 'missing required integration tests')):
        classes = {r['name'].removeprefix('TEST-').removesuffix('.xml').rsplit('.', 1)[-1]
                   for r in reports if r['kind'] == kind}
        for arg in command:
            if arg.startswith(prefix) and not set(arg[len(prefix):].split(',')) <= classes:
                raise ValueError(reason)


def export_tree(repository, revision, *, expected_tree=None):
    env = {k: os.environ[k] for k in ('PATH', 'SystemRoot') if k in os.environ}
    env.update(GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1', GIT_NO_REPLACE_OBJECTS='1',
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
    def git(*args):
        return subprocess.run(['git', '-C', str(repository), *args], capture_output=True,
                              check=True, timeout=30, env=env).stdout
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise ValueError('exact commit required')
    tree = git('rev-parse', revision + '^{tree}').decode().strip()
    if expected_tree is not None and tree != expected_tree:
        raise ValueError('export tree mismatch')
    entries = git('ls-tree', '-rz', revision).split(b'\0')
    files, modes = {}, {}
    for entry in filter(None, entries):
        metadata, raw_name = entry.split(b'\t', 1)
        mode, kind, oid = metadata.decode().split()
        if mode not in ('100644', '100755') or kind != 'blob':
            raise ValueError('unsupported git entry')
        name = raw_name.decode('utf-8')
        if any(part.lower() in ('.env', '.aws', '.scratch') for part in name.split('/')):
            raise ValueError('bundle includes private configuration; operator review required')
        files[name] = git('cat-file', 'blob', oid)
        modes[name] = mode
    validate_files(files)
    if tree_id(files, modes) != tree:
        raise ValueError('export tree mismatch')
    return files, modes, tree


def run(files, modes, image, *, docker='docker', commands=COMMANDS, it_network=None, deadline=None, admission=None):
    validate_files(files)
    if not re.fullmatch('sha256:[a-f0-9]{64}', image) or set(modes) != set(files):
        raise ValueError('pinned image and complete modes required')
    tree = tree_id(files, modes)
    if it_network is not None:
        if admission is not None:
            from tools.orbita_operator_it_policy import ITAdmission
            if not isinstance(admission, ITAdmission):
                raise ValueError('invalid IT admission')
            admission.check(tree, commands, image)
            deadline = admission.deadline(deadline)
        elif image != IT_RUNNER_IMAGE or not reviewed_it_run(tree, commands):
            raise ValueError('isolated test engine is restricted to the reviewed baseline')
    name = 'setupai-orbita-offline-' + uuid.uuid4().hex
    payload = json.dumps(dict(files={k: base64.b64encode(v).decode() for k, v in files.items()},
                              modes=modes, commands=commands)).encode()
    with tempfile.TemporaryDirectory() as config:
        env = {'SystemRoot': os.environ['SystemRoot']} if os.name == 'nt' else {}
        host = 'npipe:////./pipe/docker_engine' if os.name == 'nt' else 'unix:///var/run/docker.sock'
        prefix = [docker, '--host', host, '--config', config]
        def timeout(seconds):
            return deadline.timeout(seconds) if deadline is not None else seconds

        def control(*args, cleanup=False, **kwargs):
            limit = kwargs.pop('timeout', 30)
            return broker_command([*prefix, *args], env=env, capture_output=True,
                                  deadline=deadline, timeout=limit, cleanup=cleanup, **kwargs).stdout
        try:
            network = 'none'
            engine_env = []
            if it_network is not None:
                if not re.fullmatch('orbita-it-[a-f0-9]{32}', it_network):
                    raise ValueError('invalid test network')
                if control('network', 'inspect', '--format', '{{.Internal}}', it_network).strip() != b'true':
                    raise ValueError('internal network required')
                network = it_network
                engine_env = ['DOCKER_HOST=tcp://engine:2375', 'TESTCONTAINERS_HOST_OVERRIDE=engine']
            cid = control('create', '-i', '--name', name, '--pull=never', '--network=' + network,
                '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                '--user=1000:1000', *(['--memory=4g', '--memory-swap=4g', '--pids-limit=1024']
                    if it_network else ['--memory=2g', '--memory-swap=2g', '--pids-limit=128']),
                '--cpus=2', '--no-healthcheck', '--log-driver=none',
                '--tmpfs=/tmp:rw,exec,nosuid,nodev,size=1g', '--entrypoint=/usr/bin/env', image,
                '-i', 'HOME=/tmp', 'PATH=/opt/java/openjdk/bin:/home/runner/.local/bin:/usr/local/bin:/usr/bin:/bin',
                'JAVA_HOME=/opt/java/openjdk', *engine_env, 'python3', '-I', '-B', '-c', BOOT).decode().strip()
            spec, = json.loads(control('inspect', cid))
            host_config = spec['HostConfig']
            if (spec['Image'] != image or spec['Mounts'] or host_config['Privileged']
                    or host_config['NetworkMode'] != network or not host_config['ReadonlyRootfs']
                    or spec['Config']['User'] != '1000:1000' or host_config['CapAdd']
                    or host_config['Devices'] or 'ALL' not in host_config['CapDrop']):
                raise ValueError('container isolation mismatch')
            timeout(1200)
            with subprocess.Popen([*prefix, 'start', '-ai', cid], env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                chunks = []
                def exchange():
                    try:
                        process.stdin.write(payload)
                        process.stdin.close()
                        chunks.append(process.stdout.read(65537))
                    except OSError:
                        pass
                reader = threading.Thread(target=exchange, daemon=True)
                reader.start()
                try:
                    if deadline is None:
                        reader.join(1200)
                    else:
                        import time
                        end = time.monotonic() + 1200
                        while reader.is_alive() and time.monotonic() < end:
                            reader.join(deadline.timeout(min(1, end - time.monotonic())))
                    if reader.is_alive() or not chunks or len(chunks[0]) > 65536:
                        raise ValueError('runner timeout or output limit')
                    process.wait(timeout=timeout(5))
                    if process.returncode:
                        raise ValueError('runner infrastructure failure')
                    raw = chunks[0]
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                    reader.join(5)
            if len(raw) > 65536:
                raise ValueError('unexpected runner response')
            result = json.loads(raw)
            return result | dict(tree=tree, image=image, container=cid,
                                 network=network, live_acceptance=False)
        finally:
            control('rm', '-f', name, cleanup=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--scope', choices=['build', 'full'], default='full',
                        help='build omits PostgreSQL integration and is never full acceptance')
    args = parser.parse_args()
    bundle = json.loads(args.bundle.read_text())
    files = {k: base64.b64decode(v, validate=True) for k, v in bundle['files'].items()}
    result = run(files, bundle['modes'], args.image, commands=COMMANDS[:-1] if args.scope == 'build' else COMMANDS)
    result['scope'] = args.scope
    args.output.write_text(json.dumps(result, indent=2))
    print(json.dumps(result))
    raise SystemExit(0 if result['status'] == 'passed' else 1)


if __name__ == '__main__':
    main()
