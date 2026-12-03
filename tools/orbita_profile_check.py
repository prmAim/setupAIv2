"""Issue #64 checks. Only the trusted Linux broker has Docker access."""
import base64
import json
import re

from tools import orbita_runner, verify_orbita_postgres
from tools.draft_orbita import REGRESSION
from tools.project_gate import tree_id

# Exercise the regression on the unchanged baseline before the first model edit.
REPRO = """import runpy
import time
from unittest.mock import patch
watch = runpy.run_path('tools/watch_ci.py')['watch']
sha = 'a' * 40
tick = 0
def advance(_):
    global tick
    tick += 1
    assert tick == 1
def observe(action, *args):
    if action == 'list':
        workflow = args[args.index('--workflow') + 1]
        return [dict(headSha=sha, databaseId={'java.yml': 1, 'ci.yml': 2}[workflow])]
    state, result = {('1',0):('completed','success'), ('1',1):('completed','failure'),
                     ('2',0):('in_progress',None), ('2',1):('completed','success')}[args[0],tick]
    return dict(headSha=sha, event='push', jobs=[], url='fixture', status=state, conclusion=result)
with patch.dict(watch.__globals__, gh=observe), patch.object(time, 'sleep', advance):
    status = watch(sha, 'push', 'main', 1, 30)
if status == 0 and tick == 1:
    raise SystemExit('orbita64: stale success')
assert status == 1 and tick == 1
"""
REPRODUCTION = (('.', ('python3', '-B', '-c', REPRO)),)
CANDIDATE_STAGES = (('regression', REGRESSION), ('build', orbita_runner.COMMANDS[:-1]))


class OrbitaCheck:
    """Controller-side check. The broker is an operator-owned request/reply capability."""
    def __init__(self, profile, baseline, modes, files, snapshot, broker):
        self.profile, self.baseline, self.modes = profile, dict(baseline), dict(modes)
        self.files, self.snapshot, self.broker = files, snapshot, broker

    def __call__(self, *, deadline):
        deadline.timeout(1)
        pinned = dict(self.snapshot())
        files = dict(self.files())
        tree = tree_id(files, self.modes)
        if tree != pinned['tree'] or not re.fullmatch('[a-f0-9]{40}', pinned['head']):
            raise ValueError('candidate_changed')
        edits = None
        if tree != self.profile.project_tree:
            edits = json.loads(self.profile.pack(self.baseline, files, self.modes, tree))
        elif pinned['head'] != self.profile.revision or files != self.baseline:
            raise ValueError('candidate_changed')
        reports = self.broker(tree, edits, deadline=deadline)
        deadline.timeout(1)
        if self.snapshot() != pinned or self.files() != files:
            raise ValueError('candidate_changed')
        stages = ((('reproduction', REPRODUCTION),) if edits is None else
                  (*CANDIDATE_STAGES, ('full', orbita_runner.COMMANDS)))
        for index, (name, commands) in enumerate(stages):
            row = reports[name]
            if row['status'] == 'failed':
                _validate_failure(row, self.profile, tree, commands, name, files)
                if set(reports) != {key for key, _ in stages[:index+1]}:
                    raise ValueError('unexpected check evidence')
                return pinned | dict(status='failure', checks=[name], evidence=reports)
            self.profile.check_run(row, commands, tree, full=name == 'full')
        if set(reports) != {name for name, _ in stages}:
            raise ValueError('unexpected check evidence')
        if 'full' in reports:
            self.profile.publication_evidence(reports, tree, files)
        return pinned | dict(status='success', checks=list(reports), evidence=reports)


def _validate_failure(row, profile, tree, commands, name, files):
    stages = row['stages']
    if (row['tree'] != tree or row['image'] != profile.image or row['tracked_inputs_unchanged'] is not True
            or not re.fullmatch('[a-f0-9]{64}', row['container'])
            or not (re.fullmatch('orbita-it-[a-f0-9]{32}', row['network']) if name == 'full' else row['network'] == 'none')
            or not 0 < len(stages) <= len(commands)):
        raise ValueError('invalid failure evidence')
    for stage, (directory, command) in zip(stages, commands):
        if stage['directory'] != directory or stage['command'] != list(command):
            raise ValueError('invalid failure command')
    if name == 'full' and stages[-1]['exit'] == 0:
        passed = row | dict(status='passed')
        profile.check_run(passed, commands, tree, full=True)
        checked = verify_orbita_postgres.check_it_coverage(passed, files)
        if checked['status'] != 'failed' or checked['missing_it_classes'] != row.get('missing_it_classes'):
            raise ValueError('unconfirmed IT coverage failure')
        return
    if (any(stage['exit'] != 0 for stage in stages[:-1]) or type(stages[-1]['exit']) is not int
            or not 0 < stages[-1]['exit'] < 124):
        raise ValueError('unconfirmed command failure')
    if name == 'reproduction' and (stages[-1]['exit'] != 1 or
            not stages[-1]['diagnostic'].rstrip().endswith('orbita64: stale success')):
        raise ValueError('unconfirmed baseline regression')


def broker_checks(profile, baseline, modes, tree, edits, *, deadline):
    """Broker side: rebuild from trusted base, select fixed commands and retain one deadline."""
    deadline.timeout(1)
    if tree_id(baseline, modes) != profile.project_tree:
        raise ValueError('broker baseline changed')
    files = dict(baseline)
    if edits is None:
        if tree != profile.project_tree:
            raise ValueError('broker tree changed')
        return {'reproduction': orbita_runner.run(files, modes, profile.image, commands=REPRODUCTION, deadline=deadline)}
    files.update(profile.edits(json.dumps(edits).encode()))
    profile.pack(baseline, files, modes, tree)
    evidence = {}
    for name, commands in CANDIDATE_STAGES:
        deadline.timeout(1)
        report = orbita_runner.run(files, modes, profile.image, commands=commands, deadline=deadline)
        evidence[name] = report
        if report['status'] != 'passed':
            return evidence
        profile.check_run(report, commands, tree)
    if tree != orbita_runner.CI_WATCHER_TREE:
        raise ValueError('full IT requires the reviewed Orbita #64 tree')
    deadline.timeout(1)
    bundle = dict(modes=modes, files={p: base64.b64encode(data).decode('ascii') for p, data in files.items()})
    evidence['full'] = verify_orbita_postgres.verify(bundle, deadline=deadline)
    return evidence
