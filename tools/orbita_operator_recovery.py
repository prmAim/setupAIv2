"""One-shot recovery of the reviewed, read-only planning turn in Orbita #64."""
from contextlib import closing
import json
import sqlite3

from tools.claim_issue import verify
from tools.cycle_recovery import canonical, fingerprint
from tools.orbita_pilot_worker import PilotStop

# Digests of the closed recovery packet and stopped checkpoint from #49.
RUN = 'a8f960c877094f6c9c78d47bfecbb2d1'
CLAIM_ID = 7402891614
PACKET_DIGEST = '5cdf089ff1765052d2c8b63a6c15cc210152817600ed9659c5d33d525d190084'
SOURCE_SHA = '1d63759eb26500f3795ba6bd8f802b080adab5e9'
OLD_LAUNCH = '6d2a320093659f92385d0fe83527078500165f69df8d0ba45b9b39355c25324d'
STOPPED_PROFILE = '789392e1d7ee6f0510b69701248a614bca6dedc2146c29750566734ea57b18b7'


def recovery_packet(packet, run):
    if packet.get('issue_claimed') is False:
        return False
    template = packet | dict(setupai_commit=SOURCE_SHA, live_authorized=False)
    if run != RUN or fingerprint(template) != PACKET_DIGEST:
        raise PilotStop('orbita_scope_changed')
    return True


def verify_marker(target, github, selection, owner, run):
    marker = f'<!-- setupai:claim v1 {selection["repo"]}#{target.number} {run} {owner} -->'
    return verify(lambda **kw: target.read(github, selection, owner, **kw), marker, owner, CLAIM_ID)


def no_claim(*args):
    raise PilotStop('recovery_claim_write_denied')


def check_journal(state, owner, run):
    journal = state / 'claims'
    entry = journal / f'64.{run}.{owner}.{CLAIM_ID}'
    if (journal.is_symlink() or not journal.is_dir() or set(journal.iterdir()) != {entry}
            or entry.is_symlink() or not entry.is_file() or entry.stat().st_size):
        raise PilotStop('claim_journal_changed')


def bind_launch(recovery, run, binding, prior, reconcile):
    """Called under the host state lock, using the canonical predecessor mount paths."""
    key = 'operator-launch:' + run
    current = recovery.progress(key)
    if prior != OLD_LAUNCH or current not in (prior, binding):
        raise PilotStop('operator_launch_changed')
    if current == prior:
        if fingerprint(recovery.progress('profile:' + run)) != STOPPED_PROFILE:
            raise PilotStop('recovery_source_changed')
        reconcile(prior)
        recovery.progress(key, binding)


def resume_plan(recovery, run, packet, approval, window):
    """Archive the failed plan reservation and consume the transition in one transaction."""
    key = 'plan-recovery:' + run
    profile_key = 'profile:' + run
    engineering_key = 'engineering:' + run
    target = fingerprint([packet, approval])
    window.remaining()
    with closing(sqlite3.connect(recovery.path)) as db, db:
        db.execute('BEGIN IMMEDIATE')

        def get(name):
            row = db.execute('SELECT payload FROM progress WHERE run=?', (name,)).fetchone()
            return json.loads(row[0]) if row else None

        profile = get(profile_key)
        if not profile or profile.get('claim') != dict(repo=packet['repository'], number=64,
                run_id=run, owner=packet['owner'], claim_id=CLAIM_ID):
            raise PilotStop('recovery_claim_changed')
        receipt = get(key)
        if receipt:
            if receipt['target'] != target or profile['binding']['orbita_approval'] != approval:
                raise PilotStop('recovery_target_changed')
            return
        engineering = get(engineering_key)
        if (fingerprint(profile) != STOPPED_PROFILE or engineering != profile['engineering_checkpoint']
                or get('operator-edits:' + run) is not None):
            raise PilotStop('recovery_source_changed')
        operation = engineering_key + ':role:plan:0'
        plan = engineering['records']['role:plan:0']
        old = fingerprint([engineering['binding'], plan['parameters']])
        if db.execute('UPDATE effect SET operation=? WHERE operation=? AND binding=?',
                      (key + ':prior-plan', operation, old)).rowcount != 1:
            raise PilotStop('recovery_effect_changed')
        db.execute('INSERT INTO progress VALUES (?,?)',
                   (key, canonical(dict(target=target, prior_profile=profile))))
        del engineering['records']['role:plan:0']
        engineering.update(next_action='continue', stop_reason=None)
        del profile['engineering_checkpoint']
        profile['binding']['orbita_approval'] = approval
        profile.update(next_action='continue', stop_reason=None, failure_stage=None)
        for name, value in [(profile_key, profile), (engineering_key, engineering)]:
            db.execute('UPDATE progress SET payload=? WHERE run=?', (canonical(value), name))
        window.remaining()
