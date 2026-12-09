"""Per-criterion observations supplied by trusted adapters, never by the model."""
import json
from hashlib import sha256
import re
from pathlib import Path

from tools.orbita_operator_queue import ScopeStop


def matrix(number):
    rows = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))
    return [row for row in rows if row['id'].startswith(str(number) + '.')]


def historical_applicability(row, name, binding, proof, files, *, required_paths=None):
    """Compare an operator-supplied, complete influence manifest with the candidate.

    The trusted evidence adapter owns provenance and the manifest's coverage.
    A model verdict cannot supply either. Missing coverage is never inferred.
    """
    if (not isinstance(proof, dict) or proof.get('repository') != binding['repository']
            or proof.get('issue') != binding['issue'] or proof.get('criterion') != row['id']
            or proof.get('observation') != name):
        raise ScopeStop('queue_history_binding_changed')
    inputs = proof.get('inputs')
    links = proof.get('urls')
    if (proof.get('status') != 'passed' or proof.get('scope') != 'synthetic'
            or not re.fullmatch('[0-9a-f]{40}', str(proof.get('tree', '')))
            or not isinstance(links, list) or not links
            or any(not isinstance(url, str) or not url.startswith('https://') for url in links)
            or proof.get('coverage_complete') is not True
            or not isinstance(inputs, dict) or set(inputs) != {'code', 'dependencies', 'tests'}):
        return 'unknown'
    changed = False
    seen = set()
    for group in inputs.values():
        if not isinstance(group, dict) or not group:
            return 'unknown'
        for path, digest in group.items():
            if path in seen:
                return 'unknown'
            seen.add(path)
            if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
                return 'unknown'
            if path not in files or sha256(files[path]).hexdigest() != digest:
                changed = True
    if required_paths is not None and seen != set(required_paths):
        return 'unknown'
    return 'changed' if changed else 'applicable'


def evaluate(rows, binding, observations, *, history=None, files=None, required_history_paths=None):
    history, files = history or {}, files or {}
    result = {}
    for row in rows:
        missing, urls, historical = [], [row['source'], *row['accepted']], {}
        for name in row['observations']:
            proof = observations.get(name)
            old = history.get(name)
            if old is not None:
                applicability = historical_applicability(row, name, binding, old, files,
                                                        required_paths=required_history_paths)
                historical[name] = dict(source=old, applicability=applicability,
                                        current_tree=binding['tree'])
            if proof is None:
                if old is not None and applicability == 'applicable':
                    urls.extend(old['urls'])
                else:
                    missing.append(name + (': current verification required (' + applicability + ')'
                                          if old is not None else ': missing'))
                continue
            if not isinstance(proof, dict) or proof.get('binding') != binding:
                raise ScopeStop('queue_evidence_binding_changed')
            links = proof.get('urls')
            if (proof.get('status') != 'passed' or proof.get('scope') != 'synthetic'
                    or not isinstance(links, list) or not links
                    or any(not isinstance(url, str) or not url.startswith('https://') for url in links)):
                missing.append(name + ': unconfirmed')
            else:
                urls.extend(links)
        result[row['criterion']] = dict(met=not missing, sha=binding.get('main_sha', binding.get('merge_sha')),
            accepted=row['accepted'], history=historical,
            details=('Historical acceptance: ' + ', '.join(row['accepted']) + '; ' if row['accepted'] else '')
                + 'Current tree: ' + binding['tree'] + '; '
                + ', '.join(name + ': ' + item['applicability']
                            + ('; current verification: ' + str(observations[name].get('status', 'unconfirmed'))
                               if isinstance(observations.get(name), dict) else '')
                            for name, item in historical.items()),
            urls=list(dict.fromkeys(urls)), remainder=('Missing: ' + ', '.join(missing)
                + '; ' + row['remainder']) if missing else '')
    return result
