"""Explicit adapter ports shared by admitted operators, without pilot policy.

Subclasses supply admission and a stable scope binding. Construction grants no
authority; ProfileCycle checks admission before claim and before every effect.
"""
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class OperatorProject:
    draft: object
    baseline: dict
    file_modes: dict
    role: object
    tools: tuple
    files: object
    snapshot: object
    check: object
    review: object
    remote: object
    ci: object
    evidence: object
    issue_remote_for_claim: object
    permission: object
    target: dict
    identity: dict
    body_digest: str
    issue_snapshot: str
    approval: str
    verify_actor: object
    published_pr: object = None
    workspace: Path | None = None
    full_runner_evidence: dict | None = None
    owner_patch: dict | None = None
    candidate_runner = True
    packet_issue = None

    def goal(self, claim):
        return self.target

    def authorize(self, phase, claim):
        return self.permission(phase, self.approval, claim) is True

    def admit(self, cycle, task, claim):
        return 'operator_admission_missing'

    def scope(self, selection, policy, owner, revision):
        raise ValueError('operator_scope_missing')
