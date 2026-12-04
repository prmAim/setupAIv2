"""Replay Orbita #64's exhausted checkpoint on a temporary SQLite backup, offline."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from tools.cycle_recovery import Recovery
from tools.engineering_resume import resume_engineering
from tools.orbita_operator import checked_packet
from tools import orbita_operator_recovery as recovery
from tools.orbita_pilot_worker import MAX_REPAIRS, PilotWindow


def replay(state, root):
    if not __debug__:
        raise RuntimeError('offline replay requires enabled assertions')
    run = recovery.RUN
    closed = checked_packet(root, run, authorized=False)
    recovery.check_journal(state, closed['owner'], run)
    # A simulated grant exists only in memory, for the isolated database.
    packet = closed | dict(implementation_budget=2, live_authorized=True)
    recovery.recovery_packet(packet, run)
    with TemporaryDirectory() as temp, closing(sqlite3.connect(
            (state / 'window.sqlite').resolve().as_uri() + '?mode=ro', uri=True)) as source:
        path = Path(temp) / 'window.sqlite'
        with closing(sqlite3.connect(path)) as copy:
            source.backup(copy)
        store = Recovery(path)
        profile_key = 'profile:' + run
        key = 'engineering:' + run
        original = store.progress(profile_key)
        saved = store.progress(key)
        window = PilotWindow(store, run)
        reconciled = []

        def enter():
            recovery.bind_second_budget(store, run, 'offline-second', recovery.OLD_LAUNCH,
                                        reconciled.append, window=window, packet=packet)
            recovery.resume_second_budget(store, run, packet, original['binding']['orbita_approval'], window)

        enter()
        first_interval = store.progress(window.key)
        attempts = []
        candidate = saved['candidate'].copy()
        binding = saved['binding']

        class OfflineRole:
            bundle = Path(__file__).resolve().parents[1] / 'infra/deerflow/engineering-skills'
            profile_digest = binding['skill_profile']

            def validate(self, tools):
                assert not tools

            def execute(self, phase, skill, context, tools):
                assert phase == 'implement' and skill == 'implement'
                attempts.append(phase)
                assert len(attempts) <= 3
                candidate.update(tree=str(len(attempts)) * 40, head=str(len(attempts)) * 40)
                return dict(result='{"status":"changed"}', role=phase)

        def check():
            return candidate | dict(status='failure', checks=['offline'])

        outcome = resume_engineering(store, run, OfflineRole(), binding['goal'], [], candidate.copy, check,
                                     profile_revision=binding['profile'], max_repairs=MAX_REPAIRS)
        assert attempts == ['implement'] * 3 and outcome['stop_reason'] == 'repair_budget_exhausted'
        spent = store.progress(key)
        enter()
        assert reconciled == [recovery.EXHAUSTED_LAUNCH] and store.progress(window.key) == first_interval
        assert store.progress(key) == spent and store.progress(profile_key)['claim'] == original['claim']
        assert store.progress('budget-1:' + profile_key) == original and store.progress('budget-1:' + key) == saved
        assert checked_packet(root, run, authorized=False) == closed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--packet', required=True, type=Path)
    args = parser.parse_args()
    replay(args.state, args.packet)
    print('PASS: previous claim and journal preserved; three new implementations, no fourth; restart kept budget')
