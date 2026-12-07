"""Offline-only operator boundary for the two queue profiles of Orbita #50."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from tools.cycle_recovery import fingerprint
from tools.select_issue import Diagnostic, unique_object

REVISION = '7ef9a6d82f6c9be33dbe42a6dc0b113ef2e521b9'
TREE = '23718c204bd7b95831e87b175696e678339a89d1'
PACKET_DIGEST = '9103aa39a7d15bbc2824b908dcbe36a9249ddc41c8357fe6ad2a3d795226b594'


class ScopeStop(ValueError):
    """Operator-generated reason, safe to include in the receipt."""


def profiles():
    packet = json.loads(Path(__file__).with_name('verify_profile_queue_scopes.json').read_bytes(),
                        object_pairs_hook=unique_object)
    if fingerprint(packet) != PACKET_DIGEST:
        raise ScopeStop('offline_scope_packet_changed')
    return packet['profiles']


def profile_for(number):
    for profile in profiles():
        if profile['issue'] == number:
            return profile
    raise ScopeStop('unknown_offline_issue')


def candidate_files(profile, base, edits):
    if not isinstance(edits, dict) or not edits.keys() <= set(profile['writable_files']) & base.keys():
        raise ScopeStop('write_outside_issue_scope')
    replacements = {}
    for path, content in edits.items():
        if not isinstance(content, str) or not content or len(content.encode()) > 1024 * 1024:
            raise ScopeStop('invalid_replacement')
        replacements[path] = content.encode()
    return base | replacements


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage', 'check'))
    parser.add_argument('--issue', type=int, required=True, choices=(20, 21))
    parser.add_argument('--repository', type=Path, required=True)
    parser.add_argument('--edits-stdin', action='store_true', help='Read a JSON object of UTF-8 replacements')
    args = parser.parse_args(argv)
    try:
        return execute(args)
    except ScopeStop as exc:
        print(json.dumps(dict(status='stopped', reason=str(exc), issue=args.issue)))
    except (Diagnostic, ValueError):
        print(json.dumps(dict(status='stopped', reason='invalid_input_or_evidence', issue=args.issue)))
    return 1


def execute(args):
    from tools.orbita_runner import export_tree, verify_stage
    from tools.orbita_pilot_worker import RunnerDeadline
    from tools.project_gate import tree_id
    from tools.verify_orbita_postgres import check_it_coverage, run_reviewed

    profile = profile_for(args.issue)
    try:
        base, modes, tree = export_tree(args.repository, REVISION, expected_tree=TREE)
    except (OSError, subprocess.SubprocessError):
        raise ScopeStop('offline_git_objects_unavailable') from None
    if tree != TREE or any(modes.get(p) != '100644' for p in profile['writable_files']):
        raise ScopeStop('offline_baseline_changed')
    edits = {}
    if args.edits_stdin:
        data = sys.stdin.buffer.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise ScopeStop('oversized_edits')
        edits = json.loads(data, object_pairs_hook=unique_object)
    candidate = candidate_files(profile, base, edits)
    current = tree_id(candidate, modes)
    result = dict(issue=args.issue, revision=REVISION, tree=current, packet=PACKET_DIGEST,
                  edited=sorted(edits), live_authorized=False, reports=[])
    if args.action == 'check':
        if current != TREE:
            raise ScopeStop('candidate_requires_it_review')
        deadline = RunnerDeadline.after(3600)
        from tools.orbita_pilot_worker import PilotStop
        for check in profile['checks']:
            directory, command = check['cwd'], tuple(check['argv'])
            try:
                report = run_reviewed(candidate, modes, ((directory, command),), deadline=deadline)
                result['reports'].append(report)
                if report['status'] == 'passed':
                    stage, = report['stages']
                    verify_stage(stage, directory, command)
                    if not any(arg.startswith('-Dit.test=') for arg in command):
                        check_it_coverage(report, candidate)
                if report['status'] != 'passed':
                    result['reason'] = 'runner_checks_failed'
            except PilotStop as exc:
                result['reason'] = str(exc)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                result['reason'] = 'runner_unavailable'
            except (KeyError, TypeError, ValueError):
                result['reason'] = 'runner_evidence_unconfirmed'
            if 'reason' in result:
                result['failed_check'] = check
                break
    result['status'] = 'stopped' if 'reason' in result else 'passed'
    print(json.dumps(result))
    return int('reason' in result)
