"""One owner-approved, runner-first continuation of the stopped Orbita #64 run."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess

from tools.cycle_recovery import canonical, fingerprint
from tools.orbita_operator_recovery import RUN, OLD_LAUNCH, _progress, check_journal
from tools.orbita_pilot_worker import PilotStop, PilotWindow
from tools.verify_orbita_owner_patch import TARGET, accepted_edits, check_history
from tools.verify_orbita_profile_check import PROFILE, load_bundle

STOPPED_PROFILE = '05ad8735096b5fe0309bcae94ba635019a96af2a7a2d2e403d2b70b5f2a79f3b'


def preview(root, state, secret):
    """Host-side, closed-grant checks; remote marker readback uses operator preflight."""
    from tools.orbita_operator import checked_packet
    from tools.orbita_operator_launch import predecessor_binding
    from tools.cycle_recovery import Recovery
    from tempfile import TemporaryDirectory
    packet = checked_packet(root, RUN, authorized=False)
    if packet.get('owner_tree') != TARGET:
        raise PilotStop('orbita_scope_changed')
    repo = Path(__file__).resolve().parents[1]
    def output(*args):
        return subprocess.check_output(args, cwd=repo, text=True, timeout=30).strip()
    if (output('git','rev-parse','HEAD') != packet['setupai_commit']
            or output('git','status','--porcelain')):
        raise PilotStop('operator_revision_changed')
    docker = ['docker','--host','unix:///var/run/docker.sock']
    for image in (packet['candidate_runtime_image'], packet['runner_image']):
        if output(*docker,'image','inspect','--format','{{.Id}}',image) != image:
            raise PilotStop('operator_dependency_changed')
    if output(*docker,'ps','-q','--filter','name=^/setupai-orbita-worker-' + RUN + '$'):
        raise PilotStop('prior_worker_active')
    check_journal(state, packet['owner'], RUN)
    prior = predecessor_binding(state.resolve(strict=True), secret.resolve(strict=True), RUN)
    with TemporaryDirectory() as tmp, closing(sqlite3.connect(
            (state / 'window.sqlite').resolve().as_uri() + '?mode=ro', uri=True)) as source:
        path = Path(tmp) / 'copy.sqlite'
        with closing(sqlite3.connect(path)) as db:
            source.backup(db)
        store = Recovery(path)
        probe = packet | dict(live_authorized=True)
        bind_owner_window(store, probe, 'offline', lambda _: None, PilotWindow(store, RUN), root, prior=prior)
    return dict(authorized=False, tree=TARGET, packet=fingerprint(packet), status='verified_only')


def interrupt_publication_response(send):
    """Two planned process exits after the create intent and before local confirmation."""
    def request(method, path, payload=None):
        reply = send(method, path, payload)
        if method == 'POST' and path == 'repos/prmAim/orbita/git/refs':
            raise SystemExit(75)
        if method == 'POST' and path == 'repos/prmAim/orbita/pulls':
            raise SystemExit(76)
        return reply
    return request


def bind_owner_window(store, packet, binding, reconcile, window, root, *, prior):
    """Called under the same host launch lock as worker reconciliation."""
    if (prior != OLD_LAUNCH or packet.get('live_authorized') is not True or packet.get('owner_tree') != TARGET
            or packet.get('max_repairs') != 0 or window.key != 'orbita-window:' + RUN):
        raise PilotStop('recovery_target_changed')
    receipt = dict(binding=binding, packet=fingerprint(packet))
    if fingerprint((root / 'issue.md').read_bytes().decode('utf-8')) != packet['body_digest']:
        raise PilotStop('orbita_identity_changed')
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        key = 'operator-launch:' + RUN
        current = _progress(db, key)
        previous = _progress(db, 'owner-window:' + RUN)
        if previous is not None:
            if previous != receipt or current != binding:
                raise PilotStop('operator_launch_changed')
            window.remaining()
            return
        check_history(db)
        try:
            window.remaining()
        except PilotStop as exc:
            if str(exc) != 'pilot_deadline_exceeded':
                raise
        else:
            raise PilotStop('prior_window_active')
        base, modes = load_bundle(root / 'base.json', PROFILE.project_tree)
        edits = {k: v.decode() for k, v in accepted_edits(store, base, modes).items()}
        reconcile(current)
        db.execute('UPDATE progress SET run=? WHERE run=?', ('budget-2:' + window.key, window.key))
        db.execute('UPDATE progress SET payload=? WHERE run=?', (canonical(binding), key))
        for name, value in [(window.key, window.new_interval()), ('owner-window:' + RUN, receipt),
                            ('owner-edits:' + RUN, edits)]:
            db.execute('INSERT INTO progress VALUES (?,?)', (name, canonical(value)))


def owner_artifact(store, tree):
    records = store.progress('engineering:' + RUN)['records']
    return dict(tree=tree, plan=records['role:plan:0']['result'], red=records['check:0']['result'])


def resume_owner_window(store, packet, approval, window):
    """After a fresh marker readback, keep the prior stopped profile as evidence."""
    window.remaining()
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        launch = _progress(db, 'owner-window:' + RUN)
        if (not launch or launch['packet'] != fingerprint(packet)
                or launch['binding'] != _progress(db, 'operator-launch:' + RUN)):
            raise PilotStop('recovery_target_changed')
        key = 'profile:' + RUN
        profile = _progress(db, key)
        if _progress(db, 'budget-2:' + key) is not None:
            if profile['binding']['orbita_approval'] != approval:
                raise PilotStop('recovery_target_changed')
            return
        if fingerprint(profile) != STOPPED_PROFILE:
            raise PilotStop('recovery_source_changed')
        db.execute('INSERT INTO progress VALUES (?,?)', ('budget-2:' + key, canonical(profile)))
        del profile['engineering_checkpoint']
        profile['binding']['orbita_approval'] = approval
        profile.update(next_action='continue', stop_reason=None, failure_stage=None)
        db.execute('UPDATE progress SET payload=? WHERE run=?', (canonical(profile), key))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=preview.__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--github-token-file', required=True, type=Path)
    args = parser.parse_args()
    print(canonical(preview(args.root, args.state, args.github_token_file)))
