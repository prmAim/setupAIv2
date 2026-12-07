"""Per-criterion observations supplied by trusted adapters, never by the model."""
import json
from pathlib import Path

from tools.orbita_operator_queue import ScopeStop


def matrix(number):
    rows = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))
    return [row for row in rows if row['id'].startswith(str(number) + '.')]


def evaluate(rows, binding, observations):
    result = {}
    for row in rows:
        missing, urls = [], [row['source']]
        for name in row['observations']:
            proof = observations.get(name)
            if proof is None:
                missing.append(name + ': missing')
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
        result[row['criterion']] = dict(met=not missing, sha=binding['merge_sha'],
            urls=list(dict.fromkeys(urls)), remainder=('Missing: ' + ', '.join(missing)
                + '; ' + row['remainder']) if missing else '')
    return result
