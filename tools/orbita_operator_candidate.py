"""Claim-bound replacement tools over a pinned tree, with no filesystem access."""
from datetime import datetime
from hashlib import sha1
import json

from tools.cycle_recovery import canonical, fingerprint
from tools.draft_github import draft_commit
from tools.orbita_operator_it_policy import candidate_binding
from tools.orbita_operator_queue import ScopeStop, candidate_files


class QueueCandidate:
    def __init__(self, packet, bound, baseline, modes, recovery, requirements, parent_date):
        self.packet, self.bound, self.requirements = json.loads(canonical([packet, bound, requirements]))
        self.base, self.modes = dict(baseline), dict(modes)
        self.recovery = recovery
        self.run = self.bound['claim']['run_id']
        self.key = 'queue-candidate:' + self.run
        self.parent_date = parent_date
        self.require_unstopped()
        context = candidate_binding(self.packet, self.bound, self.base, self.base, self.modes)
        self.binding = fingerprint([context, self.requirements, parent_date])
        saved = recovery.initial_progress(self.key, dict(binding=self.binding, edits={}))
        if saved['binding'] != self.binding:
            self.refuse_binding()

    def require_unstopped(self):
        stopped = self.recovery.progress(self.key + ':stop')
        if stopped is not None:
            raise ScopeStop(stopped['reason'])

    def refuse_binding(self):
        reason = 'queue_candidate_binding_changed'
        self.recovery.initial_progress(self.key + ':stop', dict(reason=reason))
        raise ScopeStop(reason)

    def files(self):
        self.require_unstopped()
        saved = self.recovery.progress(self.key)
        if saved is None or saved['binding'] != self.binding:
            self.refuse_binding()
        files = candidate_files(self.bound['profile'], self.base, saved['edits'])
        candidate_binding(self.packet, self.bound, self.base, files, self.modes)
        return files

    def snapshot(self):
        context = candidate_binding(self.packet, self.bound, self.base, self.files(), self.modes)
        tree, head = context['tree'], self.bound['revision']
        if tree != self.bound['tree']:
            payload = draft_commit(head, tree, self.run, self.parent_date)
            author = payload['author']
            timestamp = int(datetime.fromisoformat(author['date']).timestamp())
            actor = f"{author['name']} <{author['email']}> {timestamp} +0000"
            commit = (f"tree {tree}\nparent {head}\nauthor {actor}\ncommitter {actor}\n\n"
                      f"{payload['message']}\n").encode()
            head = sha1(b'commit %d\0' % len(commit) + commit).hexdigest()
        return dict(tree=tree, head=head)

    def tools(self):
        from langchain_core.tools import tool

        @tool
        def read_candidate(paths: list[str] | None = None) -> str:
            """List pinned paths and requirements, or read selected UTF-8 files from that tree."""
            files = self.files()
            selected = [] if paths is None else paths
            if len(selected) > 100 or any(path not in files for path in selected):
                raise ScopeStop('read_outside_pinned_tree')
            return canonical(self.snapshot() | dict(requirements=self.requirements,
                paths=sorted(files), writable_files=self.bound['profile']['writable_files'],
                files={path: files[path].decode('utf-8') for path in selected}))

        @tool
        def write_candidate(edits: dict[str, str]) -> str:
            """Atomically replace existing UTF-8 files in this claim's writable scope."""
            current = self.files()
            proposed = candidate_files(self.bound['profile'], current, edits)
            candidate_binding(self.packet, self.bound, self.base, proposed, self.modes)
            replacements = {p: data.decode('utf-8') for p, data in proposed.items() if data != self.base[p]}
            self.recovery.progress(self.key, dict(binding=self.binding, edits=replacements))
            return canonical(self.snapshot())

        return [read_candidate, write_candidate]
