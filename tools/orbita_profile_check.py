"""Issue #64 checks. Only the trusted Linux broker has Docker access."""
import ast
import base64
import json
import re

from tools import orbita_runner, verify_orbita_postgres
from tools.draft_orbita import PATHS, REGRESSION
from tools.project_gate import tree_id
from tools.orbita_pilot_worker import PilotStop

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


# A child that exits successfully before the final assertion must not create a PASS.
def checked_python(script):
    wrapper = """import secrets, subprocess, sys, tempfile
marker = 'orbita64-finished-' + secrets.token_hex(16)
program = sys.argv[1] + '\\nprint(' + repr(marker) + ', flush=True)'
with tempfile.TemporaryFile() as output:
    child = subprocess.run([sys.executable, '-B', '-c', program], stdout=output)
    output.seek(max(0, output.tell()-128))
    if child.returncode or output.read().splitlines()[-1:] != [marker.encode()]:
        raise SystemExit('orbita64: check did not finish')
"""
    return (('.', ('python3', '-B', '-c', wrapper, script)),)


ADDED_TESTS = """import runpy, unittest
suite = runpy.run_path('tests/test_verification_tools.py')['WatchCiTests']
names = unittest.defaultTestLoader.getTestCaseNames(suite)
names.remove('test_waits_for_both_and_only_announces_changes')
result = unittest.TestSuite(suite(name) for name in names).run(unittest.TestResult())
assert names and result.testsRun == len(names) and not result.errors and not result.skipped
assert not result.expectedFailures and not result.unexpectedSuccesses
"""
ADDED_TEST_RED = checked_python(ADDED_TESTS + 'assert result.failures')
CANDIDATE_REPRODUCTION = checked_python(ADDED_TESTS + 'assert result.wasSuccessful()\n' + REPRO + """
from unittest import TestCase
test = TestCase()
def scenario(rows, *, bad_sha=False, bad_event=False, duplicate=False):
    index = 0
    def sleep(seconds):
        nonlocal index
        assert seconds == 1
        index += 1
    def gh(action, *args):
        if action == 'list':
            workflow = args[args.index('--workflow')+1]
            assert args[args.index('--commit')+1] == sha and args[args.index('--event')+1] == 'push'
            found = dict(headSha=sha, databaseId={'java.yml': 1, 'ci.yml': 2}[workflow])
            return [found, found] if duplicate else [found]
        outcome = rows[index][int(args[0])-1]
        return dict(headSha='b'*40 if bad_sha else sha, event='pull_request' if bad_event else 'push',
                    status='completed' if outcome else 'in_progress', conclusion=outcome, jobs=[], url='fixture')
    with patch.dict(watch.__globals__, gh=gh), patch.object(time,'sleep',sleep), patch.object(time,'monotonic',lambda:index):
        return watch(sha,'push','main',1,len(rows)-1), index
assert scenario([('success',None),(None,'success'),('success','success')]) == (0,2)
with test.assertRaises(TimeoutError):
    scenario([('success',None),(None,'success')])
for changed in ('bad_sha','bad_event','duplicate'):
    with test.assertRaises(ValueError):
        scenario([('success','success')], **{changed:True})
""")

CANDIDATE_STAGES = (('regression', REGRESSION), ('build', orbita_runner.COMMANDS[:-1]))


def regression_extension(original, proposed):
    """Keep the baseline suite; allow additional test methods and one extra mock poll."""
    fixture = b'pending, found, end("success"), end("failure")'
    try:
        old = ast.parse(original)
        new = ast.parse(proposed)
        reference = next(n for n in old.body if isinstance(n, ast.ClassDef) and n.name == 'WatchCiTests')
        candidate = next(n for n in new.body if isinstance(n, ast.ClassDef) and n.name == reference.name)
        names = {getattr(n, 'name', None) for n in reference.body}
        added = [n for n in candidate.body if isinstance(n, ast.FunctionDef) and n.name not in names]
        if not added:
            return False
        for method in added:
            if (not isinstance(method, ast.FunctionDef) or not method.name.startswith('test_')
                    or method.name in names or method.decorator_list or method.returns
                    or ast.dump(method.args) != ast.dump(ast.parse('def test(self): pass').body[0].args)):
                return False
            names.add(method.name)
        candidate.body = [n for n in candidate.body if n not in added]
        extended = original.replace(fixture + b']', fixture + b', end("success")]')
        return ast.dump(new) in (ast.dump(old), ast.dump(ast.parse(extended)))
    except (StopIteration, SyntaxError, ValueError, RecursionError):
        return False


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
        alternative = 'candidate_reproduction' in reports
        if alternative:
            if not edits or not regression_extension(self.baseline[PATHS[1]], files[PATHS[1]]):
                raise ValueError('regression suite changed')
            stages = (*CANDIDATE_STAGES, ('candidate_reproduction', CANDIDATE_REPRODUCTION),
                      ('added_test_red', ADDED_TEST_RED),
                      ('full', orbita_runner.COMMANDS[-1:]))
        red_tree = tree_id(self.profile.baseline_with_tests(self.baseline, files), self.modes) if alternative else None
        for index, (name, commands) in enumerate(stages):
            row = reports[name]
            checked_tree = self.profile.project_tree if alternative and name == 'full' else tree
            if name == 'added_test_red':
                checked_tree = red_tree
            if row['status'] == 'failed':
                _validate_failure(row, self.profile, checked_tree, commands, name, files)
                if set(reports) != {key for key, _ in stages[:index+1]}:
                    raise ValueError('unexpected check evidence')
                return pinned | dict(status='failure', checks=[name], evidence=reports)
            self.profile.check_run(row, commands, checked_tree, full=name == 'full')
        if set(reports) != {name for name, _ in stages}:
            raise ValueError('unexpected check evidence')
        if 'full' in reports:
            self.profile.publication_evidence(reports, tree, files, red_tree=red_tree)
        return pinned | dict(status='success', checks=list(reports), evidence=reports)


def _validate_failure(row, profile, tree, commands, name, files):
    stages = row['stages']
    profile.check_run_identity(row, commands, tree, full=name == 'full')
    if row['status'] != 'failed' or not isinstance(stages, list) or not 0 < len(stages) <= len(commands):
        raise ValueError('invalid failure evidence')
    for stage, (directory, command) in zip(stages[:-1], commands):
        orbita_runner.verify_stage(stage, directory, command)
    directory, command = commands[len(stages)-1]
    if stages[-1]['directory'] != directory or stages[-1]['command'] != list(command):
        raise ValueError('invalid failure command')
    if name == 'full' and stages[-1]['exit'] == 0:
        passed = row | dict(status='passed')
        profile.check_run(passed, commands, tree, full=True)
        checked = verify_orbita_postgres.check_it_coverage(passed, files)
        if checked['status'] != 'failed' or checked['missing_it_classes'] != row.get('missing_it_classes'):
            raise ValueError('unconfirmed IT coverage failure')
        return
    if type(stages[-1]['exit']) is not int or not 0 < stages[-1]['exit'] < 124:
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
        if not regression_extension(baseline[PATHS[1]], files[PATHS[1]]):
            raise PilotStop('candidate_requires_it_review')
        report = orbita_runner.run(files, modes, profile.image, commands=CANDIDATE_REPRODUCTION, deadline=deadline)
        evidence['candidate_reproduction'] = report
        if report['status'] != 'passed':
            return evidence
        profile.check_run(report, CANDIDATE_REPRODUCTION, tree)
        red_files = profile.baseline_with_tests(baseline, files)
        report = orbita_runner.run(red_files, modes, profile.image, commands=ADDED_TEST_RED, deadline=deadline)
        evidence['added_test_red'] = report
        if report['status'] != 'passed':
            return evidence
        profile.check_run(report, ADDED_TEST_RED, tree_id(red_files, modes))
        # The ITs also load deploy/ SQL fixtures. Use the entire reviewed base
        # and only the Maven stage; generated Python never reaches the IT engine.
        files = baseline
        if profile.project_tree != orbita_runner.CURRENCY_TREE:
            raise PilotStop('candidate_requires_it_review')
    deadline.timeout(1)
    bundle = dict(modes=modes, files={p: base64.b64encode(data).decode('ascii') for p, data in files.items()})
    options = {'backend_only': True} if 'candidate_reproduction' in evidence else {}
    evidence['full'] = verify_orbita_postgres.verify(bundle, deadline=deadline, **options)
    return evidence
