"""Operator composition for a single Orbita Issue, inert until ProfileCycle.run."""
import inspect
import json
from dataclasses import dataclass, replace
from pathlib import Path

from tools.claim_issue import PacketIssue
from tools.deerflow_skills import bundle_digest
from tools.cycle_ci import MainCI
from tools.cycle_closeout_https import closeout_factory, verify_token_owner
from tools.deerflow_platform import codex_model_config
from tools.cycle_recovery import canonical, fingerprint, validate_files
from tools.orbita_profile_check import OrbitaCheck
from tools.orbita_pr_gate import CHECKS, PublishedOrbitaPR
from tools.orbita_pilot_worker import CI_SECONDS, MAX_REPAIRS, RUN_SECONDS
from tools.draft import Draft
from tools.draft_github import GitHubDrafts
from tools.draft_orbita import OrbitaProfile, PATHS

PILOT_CODEX_USE = 'tools.orbita_operator_model:PilotCodexChatModel'


def pilot_codex_config():
    """Pin the subscription model and the requested reasoning effort for native subagents."""
    return codex_model_config('gpt-6.2-astra') | dict(
        use=PILOT_CODEX_USE,
        reasoning=dict(thinking='required', on_disable_request='keep_enabled', dialect='none',
                       effort=dict(values=['medium'], default='medium')),
    )


@dataclass(frozen=True)
class UnavailableOrbitaProject:
    """An incomplete operator configuration that the controller can checkpoint."""
    reason: str


@dataclass(frozen=True)
class OrbitaProject:
    draft: Draft
    baseline: dict
    file_modes: dict
    role: object
    tools: tuple
    files: object
    snapshot: object
    check: object
    review: object
    remote: object
    ci: MainCI
    evidence: object
    issue_remote_for_claim: object
    permission: object
    target: dict
    identity: dict
    body_digest: str
    issue_snapshot: str
    approval: str
    verify_actor: object
    published_pr: PublishedOrbitaPR | None = None
    workspace: Path | None = None
    full_runner_evidence: dict | None = None
    owner_patch: dict | None = None
    candidate_runner = True

    def goal(self, claim):
        return self.target

    def authorize(self, phase, claim):
        return self.permission(phase, self.approval, claim) is True

    @property
    def max_repairs(self):
        return MAX_REPAIRS if self.owner_patch is None else 0

    @property
    def packet_issue(self):
        if self.target['issue_number'] == 64:
            return PacketIssue(self.target['issue_number'], self.identity['issue_node_id'], self.body_digest)
        return None

    def scope(self, selection, policy, owner, revision):
        profile = self.draft.profile
        models = self.role.app_config.models
        if len(models) != 1:
            raise ValueError('one Codex model required')
        model = models[0]
        if isinstance(self.check, OrbitaCheck) and model.use == PILOT_CODEX_USE:
            approved = pilot_codex_config()
        else:
            approved = codex_model_config(model.model)
        if (model.model_dump(exclude_unset=True) != approved
                or self.role.app_config.llm_call.retry_max_attempts != 1):
            raise ValueError('invalid Codex provider configuration')
        return fingerprint(dict(provider=approved, selection=selection, policy=policy, owner=owner, revision=revision,
            **(dict(selection_mode='packet_issue') if self.packet_issue is not None else {}),
            **(dict(published_review="deerflow-exact-head-v1") if self.published_pr else {}),
            **(dict(runner_check='orbita64-broker-v1') if isinstance(self.check, OrbitaCheck) else {}),
            **(dict(owner_patch=fingerprint(self.owner_patch)) if self.owner_patch is not None else {}),
            limits=[self.max_repairs, RUN_SECONDS, CI_SECONDS],
            repo=profile.repo, base=profile.base, tree=profile.project_tree, image=profile.image,
            paths=PATHS, issue_snapshot=self.issue_snapshot, goal=self.target, identity=self.identity,
            workflows=self.ci.workflows if self.ci else None,
            skills=self.role.profile_digest,
            bundle=bundle_digest(self.role.bundle)))

    def admit(self, cycle, task, claim):
        p = self.draft.profile
        if (task is None or task['issue_number'] != self.target['issue_number']
                or task['repository'] != p.repo or cycle.profile['base'] != p.base
                or cycle.revision != p.revision or cycle.owner not in cycle.profile['trusted_user_ids']
                or self.scope(cycle.profile, cycle.policy, cycle.owner, cycle.revision) != self.approval):
            return 'orbita_scope_changed'
        if (not isinstance(self.draft.journal, Path) or not self.draft.journal.parent.is_dir()
                or self.draft.journal.exists() and not self.draft.journal.is_file()):
            return 'orbita_dependency_missing'
        if (self.file_modes.keys() != self.baseline.keys()
                or any(mode not in ('100644', '100755') for mode in self.file_modes.values())
                or any(self.file_modes.get(path) != '100644' for path in PATHS)):
            return 'baseline_tree_changed'
        if cycle.policy['merge'] and (self.ci is None or self.ci.repository != p.repo or set(self.ci.workflows.values()) != {
                '.github/workflows/ci.yml', '.github/workflows/java.yml'} or len(self.ci.workflows) != 2):
            return 'orbita_ci_policy_changed'
        if self.target['issue_number'] == 64 and (
                not isinstance(self.published_pr, PublishedOrbitaPR)
                or set(cycle.policy['required_checks']) != set(CHECKS)):
            return 'orbita_review_policy_changed'
        validate_files(self.baseline)
        if any(not isinstance(getattr(tool, 'name', None), str) or not callable(getattr(tool, 'invoke', None))
               or not callable(getattr(tool, 'get_input_schema', None)) for tool in self.tools):
            return 'orbita_dependency_missing'
        required = [cycle.github, cycle.post, self.files, self.snapshot, self.check,
                    getattr(self.role, 'execute', None), getattr(self.role, 'validate', None), self.permission, self.draft.with_candidate]
        if self.published_pr is None:
            required.append(self.review)
        phases = ['engineering', 'publish', 'review']
        if claim is None:
            phases.append('claim')
        if cycle.policy['merge']:
            phases.extend(('merge', 'closeout'))
            required.extend((self.ci.request, self.evidence, self.issue_remote_for_claim))
            if self.published_pr is None:
                required.extend((getattr(self.remote, 'observe', None), getattr(self.remote, 'merge', None)))
        try:
            inspect.signature(self.check).bind(deadline=None)
        except (TypeError, ValueError):
            return 'orbita_dependency_missing'
        if not all(map(callable, required)):
            return 'orbita_dependency_missing'
        if not all(self.authorize(phase, claim) for phase in phases):
            return 'orbita_permission_missing'
        self.verify_actor()
        return None


def assemble_orbita(*, profile, selection, policy, owner, goal, identity, issue_body, checked,
                    token, journal, baseline, file_modes, role, tools, files, snapshot, check=None, check_broker=None,
                    review, remote, workflows, ci_request, evidence, permission, workspace=None, full_runner_evidence=None,
                    github_request=None, owner_patch=None):
    """Trusted inputs only. Permission queries with claim=None check grants, never take a claim."""
    try:
        if (not isinstance(profile, OrbitaProfile) or selection['repo'] != profile.repo
                or goal['repository'] != profile.repo or selection['base'] != profile.base
                or not {'revision', 'goal', 'criteria', 'constraints', 'decisions'} <= goal.keys()
                or not isinstance(goal['criteria'], list) or not goal['criteria']
                or any(not isinstance(c, str) or not c.strip() for c in goal['criteria'])
                or len(set(goal['criteria'])) != len(goal['criteria'])
                or not set(checked) <= set(goal['criteria']) or len(set(checked)) != len(checked)):
            raise ValueError('invalid Orbita approval')
        if check_broker is not None:
            if check is not None or goal['issue_number'] != 64 or not callable(check_broker):
                raise ValueError('ambiguous Orbita check')
            inspect.signature(check_broker).bind(profile.project_tree, None, deadline=None)
            check = OrbitaCheck(profile, baseline, file_modes, files, snapshot, check_broker)
        goal, identity = json.loads(canonical([goal, identity]))
        publisher = GitHubDrafts(profile, None, token, request=github_request)
        draft = Draft(profile, None, None, None, publisher, journal)
        closeout = closeout_factory(goal, identity=identity, body=issue_body, checked=checked,
                                  owner=owner, token=token, transport=github_request)
        project = OrbitaProject(draft=draft, baseline=dict(baseline), file_modes=dict(file_modes),
            role=role, tools=tuple(tools), files=files, snapshot=snapshot, check=check, review=review,
            remote=remote, ci=MainCI(profile.repo, workflows, ci_request) if workflows else None,
            evidence=evidence, issue_remote_for_claim=closeout, permission=permission, target=goal,
            identity=identity, body_digest=fingerprint(issue_body), issue_snapshot=fingerprint([issue_body, checked]),
            published_pr=PublishedOrbitaPR(token, transport=github_request) if goal['issue_number'] == 64 else None,
            approval='', verify_actor=lambda: verify_token_owner(token, owner, transport=github_request),
            workspace=workspace, full_runner_evidence=full_runner_evidence, owner_patch=owner_patch)
        return replace(project, approval=project.scope(selection, policy, owner, profile.revision))
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        return UnavailableOrbitaProject('orbita_dependency_missing')
