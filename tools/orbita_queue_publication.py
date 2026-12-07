"""Queue tree profile for the existing journaled publisher; no live transport."""
from dataclasses import dataclass
import json

from tools.cycle_recovery import canonical, fingerprint
from tools.draft_orbita import OrbitaProfile
from tools.orbita_operator_queue import candidate_files
from tools.orbita_runner import verify_stage
from tools.project_gate import tree_id
from tools.orbita_operator_packet import task_for
from tools.verify_orbita_postgres import check_it_coverage


@dataclass(frozen=True)
class QueuePublicationProfile(OrbitaProfile):
    packet_json: str
    image: str
    issue: int = 20

    def pack(self, baseline, candidate, modes, tested_tree):
        scope = task_for(json.loads(self.packet_json), self.issue)['profile']
        if (set(candidate) != set(baseline) or set(modes) != set(baseline)
                or tree_id(baseline, modes) != self.project_tree
                or tree_id(candidate, modes) != tested_tree
                or any(modes.get(p) != '100644' for p in scope['writable_files'])):
            raise ValueError('queue_publication_tree_changed')
        edits = {p: candidate[p].decode('utf-8') for p in candidate if candidate[p] != baseline[p]}
        if not edits or candidate_files(scope, baseline, edits) != candidate:
            raise ValueError('queue_publication_scope_changed')
        return canonical(edits).encode()

    def edits(self, data):
        edits = json.loads(data)
        scope = task_for(json.loads(self.packet_json), self.issue)['profile']
        base = dict.fromkeys(scope['writable_files'], b'')
        validated = candidate_files(scope, base, edits)
        if not edits:
            raise ValueError('queue_publication_empty')
        return {p: validated[p] for p in edits}

    def publication_evidence(self, evidence, tree, files, *, red_tree=None):
        packet = json.loads(self.packet_json)
        full = evidence['full']
        context = full['context']
        task = task_for(packet, self.issue)
        if (full['status'] != 'passed' or full['binding'] != fingerprint(context)
                or context['packet'] != fingerprint(packet) or context['tree'] != tree
                or context['base_tree'] != self.project_tree or context['base_revision'] != self.revision
                or context['claim']['repo'] != packet['repository'] or context['claim']['number'] != self.issue
                or context['claim']['run_id'] != task['run'] or context['claim']['owner'] != packet['owner']
                or context['checks'] != task['profile']['checks'] or context['runner_image'] != self.image
                or len(full['reports']) != len(context['checks'])):
            raise ValueError('queue_publication_evidence_changed')
        for index, (report, check) in enumerate(zip(full['reports'], context['checks'], strict=True)):
            if (report['tree'] != tree or report['image'] != self.image or report['status'] != 'passed'
                    or report['tracked_inputs_unchanged'] is not True or len(report['stages']) != 1):
                raise ValueError('queue_publication_checks_changed')
            verify_stage(report['stages'][0], check['cwd'], tuple(check['argv']))
            if index == 1 and check_it_coverage(dict(report), files)['status'] != 'passed':
                raise ValueError('queue_publication_coverage_incomplete')
        return True
