"""Resume Orbita #64 at the offline broker on a private checkpoint copy."""
import argparse
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from tools.cycle_recovery import Recovery, canonical, fingerprint
from tools.orbita_operator import checked_packet
from tools.orbita_operator_recovery import RUN, check_journal
from tools.orbita_pilot_worker import RunnerDeadline, _clock_id, _now
from tools.orbita_profile_check import broker_checks
from tools.project_gate import tree_id
from tools.verify_orbita_profile_check import PROFILE, load_bundle


SOURCE = '8d6cfa78d4178ccc7f4b9db4f8e5250af6a09a7d'
TARGET = '68d906b4681c1d6c95f03e1aa894d79fafcdc904'
HISTORY = '97c7379fd469968d5cd4419f25935c11d10aabaf6f787c1b9ebb5b079d8a2f0e'
PACKET = '2e7e3deaf9d753a61f956463e87e23a6674a3f60233ad229a887b89fb5a0a960'
KEY = 'offline-owner-patch-88:' + RUN
PATCH = Path(__file__).resolve().parents[1] / 'docs/validation/orbita64-poll-8d6cfa7.patch'


def history_digest(db, *, copy):
    # Include both budgets, claim, ambiguous model intent, windows and every other
    # historical row. Only the three records owned by this rehearsal may change.
    rows = []
    for table in ('progress', 'effect', 'package', 'assigned', 'handoff'):
        records = db.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
        if copy and table in ('progress', 'effect'):
            excluded = {KEY, KEY + ':result'} if table == 'progress' else {KEY}
            records = [row for row in records if row[0] not in excluded]
        rows.append(records)
    return fingerprint(rows)


def check_history(db, *, copy=False):
    if history_digest(db, copy=copy) != HISTORY:
        raise ValueError('source checkpoint history changed')


def checkpoint_copy(source, directory):
    directory = directory.resolve()
    if directory.is_relative_to(source.parent.resolve()):
        raise ValueError('use a separate private replay directory')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'posix' and (directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077):
        raise ValueError('use a private replay directory')
    path = directory / 'owner-patch-88.sqlite'
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as original:
        check_history(original)
        if not path.exists():
            with TemporaryDirectory(dir=directory) as tmp:
                staged = Path(tmp) / 'copy'
                with closing(sqlite3.connect(staged)) as db:
                    original.backup(db)
                    check_history(db)
                    with db:
                        db.execute('INSERT INTO progress VALUES (?,?)', (KEY, canonical(TARGET)))
                try:
                    os.link(staged, path)
                except FileExistsError:
                    pass
    if path.is_symlink() or path.samefile(source):
        raise ValueError('unsafe replay destination')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        check_history(db, copy=True)
        if db.execute('SELECT payload FROM progress WHERE run=?', (KEY,)).fetchone() != (canonical(TARGET),):
            raise ValueError('missing offline acceptance receipt')
    return Recovery(path)


def accepted_edits(store, base, modes):
    edits = PROFILE.edits(canonical(store.progress('operator-edits:' + RUN)).encode())
    if tree_id(base | edits, modes) != SOURCE:
        raise ValueError('unexpected source tree')
    with TemporaryDirectory() as temp:
        root = Path(temp)
        for name, data in edits.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        subprocess.run(['git', 'apply', '-'], input=PATCH.read_text(encoding='utf-8').encode(),
                       cwd=root, check=True)
        changed = {name: (root / name).read_bytes() for name in edits}
    if tree_id(base | changed, modes) != TARGET:
        raise ValueError('unexpected accepted tree')
    return changed


def runner_once(store, tree, runner):
    if tree != TARGET:
        raise ValueError('unexpected runner tree')
    if store.reserve_effect(KEY, fingerprint([HISTORY, tree])):
        result = runner(tree)
        store.progress(KEY + ':result', result)
        return result
    result = store.progress(KEY + ':result')
    if result is None:
        raise ValueError('runner_unconfirmed')
    return result


def replay(state, packet, directory):
    if sys.platform != 'linux':
        raise ValueError('offline broker requires Linux and a private replay directory')
    closed = checked_packet(packet, RUN, authorized=False)
    if fingerprint(closed) != PACKET:
        raise ValueError('unexpected offline packet')
    check_journal(state, closed['owner'], RUN)
    store = checkpoint_copy(state / 'window.sqlite', directory)
    base, modes = load_bundle(packet / 'base.json', PROFILE.project_tree)
    edits = accepted_edits(store, base, modes)

    def run(tree):
        return broker_checks(PROFILE, base, modes, tree, {p: v.decode() for p, v in edits.items()},
                             deadline=RunnerDeadline(_clock_id(), _now() + 2400))

    reports = runner_once(store, TARGET, run)
    for stage, report in reports.items():
        if report.get('status') == 'failed':
            raise ValueError(f'runner stage failed: {stage}')
    if not PROFILE.changed_candidate_evidence(reports, TARGET, base, base | edits, modes):
        raise ValueError('runner evidence incomplete')
    with closing(sqlite3.connect(store.path)) as db:
        check_history(db, copy=True)
    return sorted(reports)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('state', 'packet', 'directory'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    print(TARGET, *replay(args.state, args.packet, args.directory))
