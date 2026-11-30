"""Snapshot existing artifact caches and build a dependency image without network.

Does not warm caches, read user settings or mutate source volumes. Output is
local and ignored. Cache contents are build inputs, not test evidence.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import uuid


def build(root, base, *, docker='docker', snapshot=None):
    if not re.fullmatch('sha256:[a-f0-9]{64}', base):
        raise ValueError('exact local image ID required')
    directory = snapshot.resolve() if snapshot else root.resolve() / uuid.uuid4().hex
    if snapshot is None:
        directory.mkdir(parents=True, exist_ok=False)
    if snapshot is None:
        for volume in ('orbita-runner-npm-cache', 'orbita-runner-m2'):
            subprocess.run([docker, 'volume', 'inspect', '--format', '{{.Name}}', volume],
                           check=True, capture_output=True, timeout=30)
    # Fixed known cache volumes and artifact subdirectories only. No settings.
    name = 'setupai-cache-snapshot-' + uuid.uuid4().hex
    try:
        if snapshot is not None:
            if not all((directory / part).is_dir() for part in ('npm/_cacache', 'm2/repository', 'm2/wrapper/dists')):
                raise ValueError('incomplete cache snapshot')
        else:
            snapshot_caches(directory, base, docker, name)
    finally:
        subprocess.run([docker, 'rm', '-f', name], capture_output=True, timeout=30)
    # Do not use BuildKit: --network=none does not disable FROM resolution.
    # This stopped container never runs candidate or dependency code.
    image_container = 'setupai-dependency-image-' + uuid.uuid4().hex
    try:
        subprocess.run([docker, 'create', '--pull=never', '--name', image_container,
                        '--network=none', '--entrypoint=/bin/true', base],
                       check=True, capture_output=True, timeout=30)
        for part in ('npm', 'm2'):
            subprocess.run([docker, 'cp', str(directory / part), image_container + ':/opt/' + part],
                           check=True, timeout=180)
        image = subprocess.run([docker, 'commit', '--change', 'USER 1000:1000', image_container],
                               check=True, capture_output=True, text=True, timeout=180).stdout.strip()
    finally:
        subprocess.run([docker, 'rm', '-f', image_container], capture_output=True, timeout=30)
    if not re.fullmatch('sha256:[a-f0-9]{64}', image):
        raise ValueError('invalid built image identity')
    result = dict(image=image, base=base, context=str(directory), network='none')
    (directory / 'result.json').write_text(json.dumps(result, indent=2))
    return result


def snapshot_caches(directory, base, docker, name):
    subprocess.run([docker, 'run', '--name', name, '--rm', '--pull=never', '--network=none', '--read-only',
            '--cap-drop=ALL', '--security-opt=no-new-privileges', '--user=1000:1000',
            '--mount', 'type=volume,source=orbita-runner-npm-cache,target=/npm,readonly',
            '--mount', 'type=volume,source=orbita-runner-m2,target=/m2,readonly',
            '--mount', f'type=bind,source={directory},target=/out', '--entrypoint=/bin/sh', base,
            '-c', 'mkdir -p /out/npm /out/m2/wrapper && cp -a /npm/_cacache /out/npm/ && '
                  'cp -a /m2/repository /out/m2/ && cp -a /m2/wrapper/dists /out/m2/wrapper/'],
            check=True, timeout=300)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--root', type=Path, default=Path('.scratch/orbita-runner-build'))
    parser.add_argument('--snapshot', type=Path, help='Reuse a previously exported operator-owned snapshot')
    args = parser.parse_args()
    print(json.dumps(build(args.root, args.base, snapshot=args.snapshot)))


if __name__ == '__main__':
    main()
