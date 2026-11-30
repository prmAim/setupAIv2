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
import uuid

from tools.cycle_recovery import validate_files
from tools.project_gate import tree_id

COMMANDS = (
    ('.', ('python3', '-B', 'tools/check_demo_schema.py')),
    ('.', ('python3', '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_dev_checks.py')),
    ('frontend', ('npm', 'ci', '--offline', '--ignore-scripts')),
    ('frontend', ('npm', 'run', 'typecheck')),
    ('frontend', ('npm', 'run', 'build')),
    ('backend', ('sh', 'mvnw', '--offline', '--batch-mode', '--no-transfer-progress', 'spotless:check', 'verify')),
)

BOOT = '''import base64,json,os,pathlib,subprocess,sys
bundle=json.load(sys.stdin)
root=pathlib.Path('/tmp/project'); root.mkdir()
for name,value in bundle['files'].items():
 p=root/name; p.parent.mkdir(parents=True,exist_ok=True)
 p.write_bytes(base64.b64decode(value)); p.chmod(int(bundle['modes'][name],8))
results=[]
for directory,command in bundle['commands']:
 log=root/'runner-output.log'
 try:
  with log.open('wb') as output:
   result=subprocess.run(command,cwd=root/directory,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,timeout=300)
  code=result.returncode
 except subprocess.TimeoutExpired: code=124
 except OSError: code=127
 tail=''
 if code and log.exists():
  with log.open('rb') as stream:
   stream.seek(max(0,log.stat().st_size-4000)); tail=stream.read(4000).decode('utf-8',errors='replace')
 results.append(dict(command=command,directory=directory,exit=code,diagnostic=tail))
 if code: break
print(json.dumps(dict(stages=results,status='passed' if len(results)==len(bundle['commands']) and all(r['exit']==0 for r in results) else 'failed')))
'''


def export_tree(repository, revision):
    def git(*args):
        return subprocess.run(['git', '-C', str(repository), *args], capture_output=True,
                              check=True, timeout=30).stdout
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise ValueError('exact commit required')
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
    tree = git('rev-parse', revision + '^{tree}').decode().strip()
    if tree_id(files, modes) != tree:
        raise ValueError('export tree mismatch')
    return files, modes, tree


def run(files, modes, image, *, docker='docker', commands=COMMANDS):
    validate_files(files)
    if not re.fullmatch('sha256:[a-f0-9]{64}', image) or set(modes) != set(files):
        raise ValueError('pinned image and complete modes required')
    tree = tree_id(files, modes)
    name = 'setupai-orbita-offline-' + uuid.uuid4().hex
    payload = json.dumps(dict(files={k: base64.b64encode(v).decode() for k, v in files.items()},
                              modes=modes, commands=commands)).encode()
    with tempfile.TemporaryDirectory() as config:
        env = {'SystemRoot': os.environ['SystemRoot']} if os.name == 'nt' else {}
        host = 'npipe:////./pipe/docker_engine' if os.name == 'nt' else 'unix:///var/run/docker.sock'
        prefix = [docker, '--host', host, '--config', config]
        def control(*args, **kwargs):
            return subprocess.run([*prefix, *args], env=env, capture_output=True, check=True,
                                  timeout=kwargs.pop('timeout', 30), **kwargs).stdout
        try:
            cid = control('create', '-i', '--name', name, '--pull=never', '--network=none',
                '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                '--user=1000:1000', '--memory=2g', '--memory-swap=2g', '--pids-limit=128',
                '--cpus=2', '--no-healthcheck', '--log-driver=none',
                '--tmpfs=/tmp:rw,exec,nosuid,nodev,size=1g', '--entrypoint=/usr/bin/env', image,
                '-i', 'HOME=/tmp', 'PATH=/opt/java/openjdk/bin:/home/runner/.local/bin:/usr/local/bin:/usr/bin:/bin',
                'JAVA_HOME=/opt/java/openjdk', 'python3', '-I', '-B', '-c', BOOT).decode().strip()
            spec, = json.loads(control('inspect', cid))
            host_config = spec['HostConfig']
            if (spec['Image'] != image or spec['Mounts'] or host_config['Privileged']
                    or host_config['NetworkMode'] != 'none' or not host_config['ReadonlyRootfs']
                    or spec['Config']['User'] != '1000:1000' or host_config['CapAdd']
                    or host_config['Devices'] or 'ALL' not in host_config['CapDrop']):
                raise ValueError('container isolation mismatch')
            raw = control('start', '-ai', cid, input=payload, timeout=1200)
            if len(raw) > 65536:
                raise ValueError('unexpected runner response')
            result = json.loads(raw)
            return result | dict(tree=tree, image=image, container=cid,
                                 network='none', live_acceptance=False)
        finally:
            control('rm', '-f', name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    bundle = json.loads(args.bundle.read_text())
    files = {k: base64.b64decode(v, validate=True) for k, v in bundle['files'].items()}
    result = run(files, bundle['modes'], args.image)
    args.output.write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == '__main__':
    main()
