"""Fixed two-path publication scope for the Orbita CI watcher pilot."""
from dataclasses import dataclass
import json
import re

from tools.cycle_recovery import validate_files
from tools.orbita_runner import COMMANDS, IT_RUNNER_IMAGE, reviewed_it_run, verify_stage
from tools.project_gate import tree_id

PATHS = ('tools/watch_ci.py', 'tests/test_verification_tools.py')
REGRESSION = (('.', ('python3', '-B', '-m', 'unittest', 'discover', '-s', 'tests',
                     '-p', 'test_verification_tools.py')),)


@dataclass(frozen=True)
class OrbitaProfile:
    revision: str
    project_tree: str
    repo = 'prmAim/orbita'
    base = 'main'
    image = IT_RUNNER_IMAGE

    def __post_init__(self):
        if any(not re.fullmatch('[a-f0-9]{40}', value) for value in (self.revision, self.project_tree)):
            raise ValueError('unpinned Orbita profile')

    def pack(self, baseline, candidate, modes, tested_tree):
        validate_files(baseline)
        validate_files(candidate)
        if (not isinstance(modes, dict) or modes.keys() != baseline.keys()
                or candidate.keys() != baseline.keys() or tree_id(baseline, modes) != self.project_tree
                or {p for p in candidate if candidate[p] != baseline[p]} != set(PATHS)
                or any(modes[p] != '100644' or not 0 < len(candidate[p]) <= 65536 for p in PATHS)
                or tree_id(candidate, modes) != tested_tree):
            raise ValueError('Orbita publication scope or tree changed')
        return json.dumps({p: candidate[p].decode('utf-8') for p in PATHS},
                          ensure_ascii=True, sort_keys=True).encode('ascii')

    def edits(self, data):
        texts = json.loads(data)
        if not isinstance(texts, dict) or set(texts) != set(PATHS):
            raise ValueError('unexpected Orbita paths')
        if any(not isinstance(s, str) or not 0 < len(s.encode('utf-8')) <= 65536 for s in texts.values()):
            raise ValueError('invalid Orbita content')
        return {p: texts[p].encode('utf-8') for p in PATHS}

    @staticmethod
    def baseline_with_tests(baseline, candidate):
        return baseline | {PATHS[1]: candidate[PATHS[1]]}

    def check_run_identity(self, report, commands, tree, *, full=False):
        network = report['network']
        valid_network = (isinstance(network, str) and re.fullmatch('orbita-it-[a-f0-9]{32}', network)
                         and reviewed_it_run(tree, commands)) if full else network == 'none'
        if (not valid_network or report['tree'] != tree or report['image'] != self.image
                or report['tracked_inputs_unchanged'] is not True
                or not re.fullmatch('[a-f0-9]{64}', report['container'])):
            raise ValueError('invalid Orbita runner evidence')

    def check_run(self, report, commands, tree, *, full=False):
        self.check_run_identity(report, commands, tree, full=full)
        stages = report['stages']
        if report['status'] != 'passed' or not isinstance(stages, list) or len(stages) != len(commands):
            raise ValueError('invalid Orbita runner evidence')
        for stage, (directory, argv) in zip(stages, commands):
            verify_stage(stage, directory, argv)

    def changed_candidate_evidence(self, evidence, tree, base, candidate, modes):
        if not {'regression', 'build', 'candidate_reproduction', 'added_test_red', 'full'} <= evidence.keys():
            return False
        red_tree = tree_id(self.baseline_with_tests(base, candidate), modes)
        return self.publication_evidence(evidence, tree, base, red_tree=red_tree)

    def publication_evidence(self, evidence, tree, files, *, red_tree=None):
        self.check_run(evidence['regression'], REGRESSION, tree)
        self.check_run(evidence['build'], COMMANDS[:-1], tree)
        if 'full' not in evidence:
            return False
        from tools.verify_orbita_postgres import check_it_coverage
        if 'candidate_reproduction' in evidence:
            from tools.orbita_profile_check import ADDED_TEST_RED, CANDIDATE_REPRODUCTION
            if not isinstance(red_tree, str) or not re.fullmatch('[a-f0-9]{40}', red_tree):
                raise ValueError('missing baseline regression tree')
            self.check_run(evidence['candidate_reproduction'], CANDIDATE_REPRODUCTION, tree)
            self.check_run(evidence['added_test_red'], ADDED_TEST_RED, red_tree)
            self.check_run(evidence['full'], COMMANDS[-1:], self.project_tree, full=True)
        else:
            self.check_run(evidence['full'], COMMANDS, tree, full=True)
        if check_it_coverage(dict(evidence['full']), files)['status'] != 'passed':
            raise ValueError('missing Orbita integration tests')
        return True
