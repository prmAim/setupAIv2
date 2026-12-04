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
# Exact launch and terminal profile of the spent implementation budget in #49.
EXHAUSTED_LAUNCH = '3c8607e22086d25241711dc2367672bf2b9e427f23e54c79848b9c08d0221a00'
EXHAUSTED_PROFILE = 'a018a07ed9efe1b32f9ddc32bb393f12d063913099f6ab5826eea0b3cee01f34'


def recovery_packet(packet, run):
    if 'owner_tree' in packet:
        from tools.verify_orbita_owner_patch import TARGET
        if (packet['owner_tree'] != TARGET or packet.get('issue_claimed') is not True
                or packet.get('new_window') is not True or 'implementation_budget' in packet
                or type(packet.get('max_repairs')) != int or packet['max_repairs'] != 0):
            raise PilotStop('orbita_scope_changed')
    if 'implementation_budget' in packet and (type(packet['implementation_budget']) is not int
            or packet['implementation_budget'] != 2 or packet.get('new_window') is not True):
        raise PilotStop('orbita_scope_changed')
    if 'new_window' in packet and (packet.get('issue_claimed') is not True or packet['new_window'] is not True):
        raise PilotStop('orbita_scope_changed')
    if packet.get('issue_claimed') is False:
        return False
    template = packet | dict(setupai_commit=SOURCE_SHA, live_authorized=False)
    template.pop('new_window', None)
    template.pop('implementation_budget', None)
    if 'owner_tree' in template:
        del template['owner_tree']
        template['max_repairs'] = 2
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


def bind_launch(recovery, run, binding, prior, reconcile, *, window, new_window):
    """Called under the host state lock, using the canonical predecessor mount paths."""
    key = 'operator-launch:' + run
    current = recovery.progress(key)
    if prior != OLD_LAUNCH or current not in (prior, binding):
        raise PilotStop('operator_launch_changed')
    if current == binding or not new_window:
        window.remaining()
    if current == prior:
        if fingerprint(recovery.progress('profile:' + run)) != STOPPED_PROFILE:
            raise PilotStop('recovery_source_changed')
        if not new_window:
            reconcile(prior)
            recovery.progress(key, binding)
            return
        try:
            window.remaining()
        except PilotStop as exc:
            if str(exc) != 'pilot_deadline_exceeded':
                raise
        else:
            raise PilotStop('prior_window_active')
        if recovery.progress(window.key + ':ci') is not None or recovery.progress('previous-window:' + run) is not None:
            raise PilotStop('window_history_changed')
        reconcile(prior)
        # Only this exact pre-implementation stop can roll over. Archive the
        # expired interval together with the change of launch binding.
        with closing(sqlite3.connect(recovery.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM progress WHERE run IN (?,?)',
                          (window.key + ':ci', 'previous-window:' + run)).fetchone():
                raise PilotStop('window_history_changed')
            if db.execute('UPDATE progress SET payload=? WHERE run=? AND payload=?',
                          (canonical(binding), key, canonical(prior))).rowcount != 1:
                raise PilotStop('operator_launch_changed')
            if db.execute('UPDATE progress SET run=? WHERE run=?',
                          ('previous-window:' + run, window.key)).rowcount != 1:
                raise PilotStop('pilot_clock_unconfirmed')
            db.execute('INSERT INTO progress VALUES (?,?)', (window.key, canonical(window.new_interval())))


def _progress(db, key):
    row = db.execute('SELECT payload FROM progress WHERE run=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def bind_second_budget(recovery, run, binding, prior, reconcile, *, window, packet):
    """Under the host launch lock consume the single approved rollover, before worker creation."""
    if run != RUN or prior != OLD_LAUNCH or packet.get('live_authorized') is not True:
        raise PilotStop('operator_launch_changed')
    receipt = dict(binding=binding, packet=fingerprint(packet))
    key = 'operator-launch:' + run
    with closing(sqlite3.connect(recovery.path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        current = _progress(db, key)
        saved = _progress(db, 'budget-2-launch:' + run)
        if saved is not None:
            if saved != receipt or current != binding:
                raise PilotStop('operator_launch_changed')
            window.remaining()
            return
        if current != EXHAUSTED_LAUNCH or current == binding:
            raise PilotStop('operator_launch_changed')
        if (fingerprint(_progress(db, 'profile:' + run)) != EXHAUSTED_PROFILE
                or _progress(db, 'operator-edits:' + run) is not None
                or _progress(db, window.key + ':ci') is not None):
            raise PilotStop('recovery_source_changed')
        try:
            window.remaining()
        except PilotStop as exc:
            if str(exc) != 'pilot_deadline_exceeded':
                raise
        reconcile(current)
        if db.execute('UPDATE progress SET run=? WHERE run=?',
                      ('budget-1:' + window.key, window.key)).rowcount != 1:
            raise PilotStop('pilot_clock_unconfirmed')
        db.execute('INSERT INTO progress VALUES (?,?)', (window.key, canonical(window.new_interval())))
        db.execute('UPDATE progress SET payload=? WHERE run=?', (canonical(binding), key))
        db.execute('INSERT INTO progress VALUES (?,?)', ('budget-2-launch:' + run, canonical(receipt)))


def resume_second_budget(recovery, run, packet, approval, window):
    """After marker readback, archive the first ledger and reuse its confirmed plan only."""
    window.remaining()
    with closing(sqlite3.connect(recovery.path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        launch = _progress(db, 'budget-2-launch:' + run)
        if (run != RUN or not launch or launch['packet'] != fingerprint(packet)
                or launch['binding'] != _progress(db, 'operator-launch:' + run)):
            raise PilotStop('recovery_target_changed')
        profile_key = 'profile:' + run
        key = 'engineering:' + run
        profile = _progress(db, profile_key)
        claim = dict(repo=packet['repository'], number=64, run_id=run, owner=packet['owner'], claim_id=CLAIM_ID)
        if not profile or profile.get('claim') != claim or profile['binding']['orbita_approval'] != approval:
            raise PilotStop('recovery_claim_changed')
        if _progress(db, 'budget-2-worker:' + run) == launch:
            return
        engineering = _progress(db, key)
        if (fingerprint(profile) != EXHAUSTED_PROFILE or engineering != profile['engineering_checkpoint']
                or _progress(db, 'operator-edits:' + run) is not None):
            raise PilotStop('recovery_source_changed')
        records = engineering['records']
        effects = {key + ':' + name: fingerprint([engineering['binding'], record['parameters']])
                   for name, record in records.items()}
        if dict(db.execute('SELECT operation,binding FROM effect WHERE operation GLOB ?', (key + ':*',))) != effects:
            raise PilotStop('recovery_effect_changed')
        # A crash rolls back the archives, reservations and receipt together.
        for name in (key, profile_key):
            db.execute('UPDATE progress SET run=? WHERE run=?', ('budget-1:' + name, name))
        db.execute("UPDATE effect SET operation='budget-1:' || operation WHERE operation GLOB ?", (key + ':*',))
        keep = ('snapshot:0', 'role:plan:0')
        for name in keep:
            operation = key + ':' + name
            db.execute('INSERT INTO effect VALUES (?,?)', (operation, effects[operation]))
        engineering['records'] = {name: records[name] for name in keep}
        engineering.pop('outcome')
        engineering.update(next_action='continue', stop_reason=None)
        for name in ('engineering', 'engineering_checkpoint', 'counters'):
            profile.pop(name)
        profile.update(next_action='continue', stop_reason=None, failure_stage=None)
        for name, value in ((key, engineering), (profile_key, profile), ('budget-2-worker:' + run, launch)):
            db.execute('INSERT INTO progress VALUES (?,?)', (name, canonical(value)))
        window.remaining()


def resume_plan(recovery, run, packet, approval, window):
    """Archive the failed plan reservation and consume the transition in one transaction."""
    key = 'plan-recovery:' + run
    profile_key = 'profile:' + run
    engineering_key = 'engineering:' + run
    target = fingerprint([packet, approval])
    window.remaining()
    with closing(sqlite3.connect(recovery.path)) as db, db:
        db.execute('BEGIN IMMEDIATE')

        profile = _progress(db, profile_key)
        if not profile or profile.get('claim') != dict(repo=packet['repository'], number=64,
                run_id=run, owner=packet['owner'], claim_id=CLAIM_ID):
            raise PilotStop('recovery_claim_changed')
        receipt = _progress(db, key)
        if receipt:
            if receipt['target'] != target or profile['binding']['orbita_approval'] != approval:
                raise PilotStop('recovery_target_changed')
            return
        engineering = _progress(db, engineering_key)
        if (fingerprint(profile) != STOPPED_PROFILE or engineering != profile['engineering_checkpoint']
                or _progress(db, 'operator-edits:' + run) is not None):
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
