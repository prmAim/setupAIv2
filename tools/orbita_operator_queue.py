"""Offline-only operator boundary for the two queue profiles of Orbita #50."""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from tools.cycle_recovery import fingerprint, completion_ready, completion_sha
from tools.orbita_pilot_worker import PilotStop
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


def confirmed_predecessor(recovery, repository, predecessor, run):
    """Require full closeout and confirmed assignment of the second run."""
    if not re.fullmatch('[a-f0-9]{32}', str(predecessor)) or predecessor == run:
        raise ScopeStop('queue_predecessor_required')
    previous = recovery.progress(predecessor) or {}
    task = dict(repository=repository, issue_number=21, run_id=run, ready=True)
    if (not completion_ready(previous) or not previous['closeout']['complete']
            or previous.get('next_action') != 'dispatched'
            or previous['binding']['expected']['repository'] != repository
            or previous['binding']['expected']['issue_number'] != 20
            or previous['binding']['expected']['base'] != 'main'
            or recovery.handoff(predecessor) != dict(task=task) or previous.get('task') != task):
        raise ScopeStop('queue_predecessor_unconfirmed')
    return previous


def claim_profile(recovery, claim, *, repository, revision, tree, predecessor=None):
    """Bind a verified controller claim to its scope and durable predecessor.

    The caller owns claim verification and exports the exact revision locally.
    This receipt grants neither live execution nor IT access to a new tree.
    """
    if (claim.get('repo') != repository or type(claim.get('number')) is not int
            or not re.fullmatch('[a-f0-9]{32}', str(claim.get('run_id')))
            or any(type(claim.get(k)) is not int or claim[k] <= 0 for k in ('owner', 'claim_id'))
            or any(not re.fullmatch('[a-f0-9]{40}', str(v)) for v in (revision, tree))):
        raise ScopeStop('queue_claim_invalid')
    profile = profile_for(claim['number'])
    previous = None
    if claim['number'] == 20:
        if predecessor is not None or revision != REVISION:
            raise ScopeStop('queue_initial_base_changed')
    else:
        previous = confirmed_predecessor(recovery, repository, predecessor, claim['run_id'])
        if completion_sha(previous) != revision:
            raise ScopeStop('queue_predecessor_unconfirmed')
    receipt = dict(claim=claim, packet=PACKET_DIGEST, profile=profile,
                   revision=revision, tree=tree, predecessor=predecessor,
                   predecessor_digest=fingerprint(previous) if previous else None,
                   live_authorized=False)
    key = 'queue-profile:' + claim['run_id']
    if recovery.initial_progress(key, receipt) != receipt:
        raise ScopeStop('queue_claim_profile_changed')
    return receipt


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
    parser.add_argument('--controller-state', type=Path, help='Existing offline controller SQLite checkpoint')
    parser.add_argument('--run', help='Claim run in that checkpoint')
    parser.add_argument('--predecessor', help='Completed run for issue 20 (required for claimed issue 21)')
    parser.add_argument('--packet', type=Path, help='Sealed disabled pair packet')
    args = parser.parse_args(argv)
    try:
        return execute(args)
    except (ScopeStop, PilotStop) as exc:
        print(json.dumps(dict(status='stopped', reason=str(exc), issue=args.issue)))
    except (Diagnostic, ValueError, OSError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError):
        print(json.dumps(dict(status='stopped', reason='invalid_input_or_evidence', issue=args.issue)))
    except RuntimeError:
        print(json.dumps(dict(status='stopped', reason='runner_unavailable', issue=args.issue)))
    return 1


def execute(args):
    from tools.orbita_runner import export_tree, verify_stage
    from tools.orbita_pilot_worker import RunnerDeadline
    from tools.project_gate import tree_id
    from tools.verify_orbita_postgres import check_it_coverage, run_reviewed

    profile = profile_for(args.issue)
    revision, expected_tree = REVISION, TREE
    receipt = None
    if args.controller_state is not None:
        from tools.cycle_recovery import Recovery
        if not args.controller_state.is_file() or not re.fullmatch('[a-f0-9]{32}', str(args.run)):
            raise ScopeStop('queue_checkpoint_required')
        recovery = Recovery(args.controller_state)
        saved = recovery.progress('profile:' + args.run) or {}
        claim = saved.get('claim', {})
        bound = saved.get('claim_profile') or {}
        if (claim.get('number') != args.issue or claim.get('run_id') != args.run
                or saved.get('binding', {}).get('profile', {}).get('repo') != 'prmAim/orbita'
                or bound.get('claim') != claim):
            raise ScopeStop('queue_checkpoint_claim_mismatch')
        revision, expected_tree = bound.get('revision'), bound.get('tree')
        receipt = claim_profile(recovery, claim, repository='prmAim/orbita', revision=revision,
                                tree=expected_tree, predecessor=args.predecessor)
        if receipt != bound or saved['binding'].get('revision') != revision:
            raise ScopeStop('queue_checkpoint_profile_mismatch')
    elif args.run is not None or args.predecessor is not None:
        raise ScopeStop('queue_checkpoint_required')
    try:
        base, modes, tree = export_tree(args.repository, revision, expected_tree=expected_tree)
    except (OSError, subprocess.SubprocessError):
        raise ScopeStop('offline_git_objects_unavailable') from None
    if tree != expected_tree or any(modes.get(p) != '100644' for p in profile['writable_files']):
        raise ScopeStop('offline_baseline_changed')
    edits = {}
    if args.edits_stdin:
        data = sys.stdin.buffer.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise ScopeStop('oversized_edits')
        edits = json.loads(data, object_pairs_hook=unique_object)
    candidate = candidate_files(profile, base, edits)
    current = tree_id(candidate, modes)
    result = dict(issue=args.issue, revision=revision, tree=current, packet=PACKET_DIGEST,
                  edited=sorted(edits), live_authorized=False, reports=[])
    if receipt is not None:
        result['claim_profile'] = receipt
    if args.packet is not None:
        from tools.orbita_operator_packet import read_packet, local_revision
        from tools.orbita_operator_it_policy import candidate_binding, check_candidate
        if receipt is None:
            raise ScopeStop('queue_packet_claim_required')
        packet = read_packet(args.packet)
        if packet['operator_commit'] != local_revision():
            raise ScopeStop('queue_operator_revision_changed')
        context = candidate_binding(packet, receipt, base, candidate, modes)
        result['it_binding'] = context
        result['it_binding_digest'] = fingerprint(context)
        if args.action == 'check':
            result.update(check_candidate(context, candidate, modes, recovery, deadline=None))
        else:
            result['status'] = 'passed'
            result['it_status'] = 'grant_and_review_required'
        print(json.dumps(result))
        return 0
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
