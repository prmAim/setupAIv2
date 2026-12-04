"""Synthetic operator packet for offline grant checks."""
from tools import orbita_operator as op


def sample_packet():
    return dict(live_authorized=False, issue_claimed=False, selection_mode='packet_issue',
            setupai_commit='a'*40, candidate_runtime_image='sha256:'+'b'*64,
            body_digest='7efe9f46a543109aa083c28af0c324817afc7f94d34427a1f8f307b6882ec600', criteria=['fixture'],
            branch_format='setupai/64-<run_id>', repository=op.PROFILE.repo, issue_number=64,
            owner=35400207, repository_id=1450352775, issue_node_id='I_kwDOVnKgh88AAAABk1f3UQ',
            base=op.PROFILE.revision, tree=op.PROFILE.project_tree, runner_image=op.PROFILE.image,
            paths=list(op.PATHS), prior_runner_tree=op.CI_WATCHER_TREE, next_issue_enabled=False,
            max_repairs=2, total_seconds=3600, ci_seconds=1800, full_check_commands=op.COMMANDS,
            pr_required_checks=list(op.CHECKS), integration_id=15368,
            main_ci={'411235444':'.github/workflows/ci.yml','420351990':'.github/workflows/java.yml'})
