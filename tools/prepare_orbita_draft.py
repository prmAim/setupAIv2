"""Prepare a local Git commit from trusted full-run evidence. No push or PR."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from tools.draft import verify_prepared_commit
from tools.orbita_runner import COMMANDS, IT_BASELINE_TREE, IT_RUNNER_IMAGE, REVIEWED_IT_TREES
from tools.verify_orbita_postgres import check_it_coverage

REVIEWED_BASE = '81414767b80be77444675872aba1c34892d69b93'


def verify_stage(stage, directory, command):
    reports = stage['test_reports']
    if (stage['directory'] != directory or stage['command'] != list(command)
            or type(stage['exit']) is not int or stage['exit'] != 0 or stage['missing_classes'] != []):
        raise ValueError('gate stage mismatch')
    if directory != 'backend':
        return
    families = {'surefire-reports', 'failsafe-reports'} if command[-1] == 'verify' else {'surefire-reports'}
    if {r['kind'] for r in reports} != families:
        raise ValueError('missing Maven reports')
    for record in reports:
        if (not all(type(record[k]) is int for k in ('tests', 'errors', 'failures', 'skipped'))
                or record['tests'] <= 0 or any(record[k] for k in ('errors', 'failures', 'skipped'))):
            raise ValueError('Maven tests did not pass')
    classes = {r['name'].removeprefix('TEST-').removesuffix('.xml').rsplit('.', 1)[-1]
               for r in reports if r['kind'] == 'surefire-reports'}
    for arg in command:
        if arg.startswith('-Dtest=') and not set(arg[7:].split(',')) <= classes:
            raise ValueError('missing required architecture tests')


def prepare(repository, base, evidence_bytes):
    evidence = json.loads(evidence_bytes)
    tree = evidence['tree']
    if (base != REVIEWED_BASE or tree not in REVIEWED_IT_TREES
            or tree == IT_BASELINE_TREE or evidence['image'] != IT_RUNNER_IMAGE
            or evidence['status'] != 'passed' or evidence['tracked_inputs_unchanged'] is not True
            or evidence.get('missing_it_classes') != []
            or len(evidence['stages']) != len(COMMANDS)):
        raise ValueError('full passing reviewed tree required')
    for stage, (directory, command) in zip(evidence['stages'], COMMANDS, strict=True):
        verify_stage(stage, directory, command)

    def git(*args, **kwargs):
        return subprocess.run(['git', '--no-replace-objects', '-C', str(repository), *args], capture_output=True,
                              check=True, timeout=30, **kwargs).stdout.decode().strip()

    if git('rev-parse', base + '^{tree}') != IT_BASELINE_TREE or git('write-tree') != tree:
        raise ValueError('base or staged tree differs from evidence')
    files = git('ls-tree', '-r', '--name-only', tree).splitlines()
    if check_it_coverage(evidence, files)['status'] != 'passed':
        raise ValueError('incomplete IT evidence')
    # Stable inputs make repeated preparation of the same evidence idempotent.
    # Keep the receipt portable across Windows/Linux checkout line endings.
    digest = sha256(json.dumps(evidence, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    date = git('show', '-s', '--format=%cI', base)
    env = os.environ.copy()
    for role in ('AUTHOR', 'COMMITTER'):
        env.update({f'GIT_{role}_NAME': 'SetupAI', f'GIT_{role}_EMAIL': 'setupai@users.noreply.github.com',
                    f'GIT_{role}_DATE': date})
    head = git('-c', 'commit.gpgSign=false', 'commit-tree', tree, '-p', base, '-m',
               'test: run notification delivery and annotation on dedicated threads',
               '-m', 'Verification-SHA256: ' + digest, env=env)
    actual, tested, parents = git('show', '-s', '--format=%H %T %P', head).split(' ', 2)
    verify_prepared_commit(dict(sha=actual, tree=dict(sha=tested),
                                parents=[dict(sha=p) for p in parents.split()]), head, tree, base)
    return dict(head=head, tree=tree, base=base, evidence_sha256=digest, published=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', type=Path, required=True)
    parser.add_argument('--base', required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.repository, args.base, args.evidence.read_bytes())))
