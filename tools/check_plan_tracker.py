"""Read-only plan validation. Offline success never implies current GitHub agreement."""
import argparse
import json
from pathlib import Path
import re
import subprocess


DEFAULT_PLAN = Path(__file__).resolve().parents[1] / 'docs/plans/deerflow-autonomous-cycle.md'
REPOSITORY = 'prmAim/setupAIv2'


def read_plan(path):
    blocks = re.findall(r'^```tracker-plan\n(.*?)\n```\s*$',
                        path.read_text(encoding='utf-8-sig'), re.M | re.S)
    if len(blocks) != 1:
        raise ValueError('expected one tracker-plan block')
    entries = json.loads(blocks[0])
    if not isinstance(entries, list) or not entries:
        raise ValueError('expected nonempty plan list')
    numbers = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {'number', 'kind', 'role', 'successors'}:
            raise ValueError('invalid plan entry fields')
        number = entry['number']
        if type(number) is not int or number <= 0 or number in numbers:
            raise ValueError('invalid or duplicate number')
        numbers.add(number)
        if entry['kind'] not in ('issue', 'pr') or entry['role'] not in (
                'active', 'next', 'separate', 'completed', 'superseded'):
            raise ValueError('invalid kind or role')
        successors = entry['successors']
        if not isinstance(successors, list) or any(type(n) is not int for n in successors):
            raise ValueError('invalid successors')
        if (entry['role'] == 'superseded') != bool(successors):
            raise ValueError('superseded requires successors; other roles cannot have successors')
    for entry in entries:
        if any(n not in numbers or n == entry['number'] for n in entry['successors']):
            raise ValueError('successor must reference another declared entry')
    edges = {e['number']: set(e['successors']) for e in entries}
    while edges:
        leaves = {n for n, successors in edges.items() if not successors}
        if not leaves:
            raise ValueError('successor cycle')
        edges = {n: successors - leaves for n, successors in edges.items() if n not in leaves}
    return entries


def compare(entries, snapshot):
    if not isinstance(snapshot, dict) or snapshot.get('repository') != REPOSITORY:
        raise ValueError('wrong snapshot repository')
    items = snapshot.get('items')
    if not isinstance(items, list):
        raise ValueError('missing snapshot items')
    observed = {}
    for item in items:
        if not isinstance(item, dict) or type(item.get('number')) is not int:
            raise ValueError('invalid snapshot item')
        key = (item.get('kind'), item['number'])
        if key[0] not in ('issue', 'pr') or key in observed:
            raise ValueError('invalid or duplicate snapshot item')
        if item.get('state') not in ('OPEN', 'CLOSED', 'MERGED'):
            raise ValueError('unknown tracker state')
        if key[0] == 'issue' and (item['state'] == 'MERGED' or item.get('stateReason') not in (
                None, '', 'COMPLETED', 'NOT_PLANNED', 'REOPENED')):
            raise ValueError('unknown issue state reason')
        observed[key] = item
    if set(observed) != {(e['kind'], e['number']) for e in entries}:
        raise ValueError('incomplete or unrelated snapshot')
    errors = []
    for entry in entries:
        item = observed[entry['kind'], entry['number']]
        role = entry['role']
        expected = 'OPEN' if role in ('active', 'next', 'separate') else 'CLOSED'
        if entry['kind'] == 'pr' and role == 'completed':
            expected = 'MERGED'
        reason = {'completed': 'COMPLETED', 'superseded': 'NOT_PLANNED'}.get(role)
        if item['state'] != expected or (entry['kind'] == 'issue' and reason
                                        and item.get('stateReason') != reason):
            errors.append(f"#{entry['number']}: {role} expects {expected}"
                          + (f'/{reason}' if reason and entry['kind'] == 'issue' else ''))
    return errors


def fetch(entries):
    """Only explicit gh view reads; no shell, writes, retries or credential changes."""
    items = []
    for entry in entries:
        fields = 'number,state,stateReason' if entry['kind'] == 'issue' else 'number,state'
        result = subprocess.run(['gh', entry['kind'], 'view', str(entry['number']),
                                 '--repo', REPOSITORY, '--json', fields],
                                capture_output=True, text=True, encoding='utf-8',
                                timeout=30, check=True)
        item = json.loads(result.stdout)
        if not isinstance(item, dict):
            raise ValueError('invalid GitHub response')
        items.append({**item, 'kind': entry['kind']})
    return {'repository': REPOSITORY, 'items': items}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, default=DEFAULT_PLAN)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--snapshot', type=Path)
    modes.add_argument('--github', action='store_true', help='read current statuses with gh view')
    args = parser.parse_args()
    try:
        entries = read_plan(args.plan)
    except (OSError, ValueError, TypeError) as error:
        print(f'FAIL: invalid plan ({error})')
        return 1
    if args.github or args.snapshot:
        try:
            snapshot = fetch(entries) if args.github else json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
            errors = compare(entries, snapshot)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            # Never print remote stderr, bodies, credentials or malformed payloads.
            print('NOT_VERIFIED: tracker unavailable, incomplete or invalid')
            return 2
        for error in errors:
            print(f'FAIL: {error}')
        if errors:
            return 1
        source = 'GitHub readback (non-atomic)' if args.github else 'snapshot only; current tracker NOT_RUN'
        print(f'PASS: declared plan statuses match {source}; criteria require review')
        return 0
    print('PASS: plan structure; tracker NOT_RUN')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
