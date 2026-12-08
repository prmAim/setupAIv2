"""Durable queue budgets. These limits never grant permission for live effects."""
import json
import math
import os
import signal
import subprocess

from tools.cycle_recovery import canonical, completion_ready, fingerprint
from tools.orbita_operator_packet import validate
from tools import orbita_pilot_worker as pilot


class QueueWindow:
    def __init__(self, recovery, packet, run, *, repository):
        validate(packet)
        self.packet = json.loads(canonical(packet))
        self.recovery, self.run = recovery, run
        first = packet['tasks'][0]['run']
        self.runs = [first, fingerprint([first, repository, 21])[:32]]
        if repository not in (packet['repository'], 'fixture/orbita') or run not in self.runs:
            raise pilot.PilotStop('queue_task_changed')
        self.repository, self.number = repository, 20 + self.runs.index(run)
        self.key = 'queue-window:' + first
        self.binding = dict(packet=fingerprint(packet), repository=repository, runs=self.runs)
        self.task = pilot.PilotWindow(recovery, run, run_seconds=packet['limits']['seconds_per_task'])
        self.max_repairs = packet['limits']['repairs_per_task']
        # PilotWindow is the single implementation of the per-task and CI clock.
        if (packet['limits']['seconds_per_task'] != (5400 if packet['schema'] == 2 else pilot.RUN_SECONDS)
                or packet['limits']['ci_seconds_per_task'] != pilot.CI_SECONDS):
            raise pilot.PilotStop('queue_window_policy_changed')

    def stop(self, reason):
        saved = self.recovery.initial_progress(self.key + ':stop', dict(run=self.run, reason=reason))
        raise pilot.PilotStop(saved['reason'])

    def start(self):
        saved = self.recovery.progress(self.key)
        if saved is None and self.number != 20:
            self.stop('queue_predecessor_unconfirmed')
        saved = self.recovery.initial_progress(self.key,
            dict(binding=self.binding, boot=self.task.boot, start=pilot._now()))
        if saved['binding'] != self.binding:
            self.stop('queue_packet_changed')
        if self.number == 21:
            previous = self.recovery.progress(self.runs[0]) or {}
            expected = dict(repository=self.repository, issue_number=21, run_id=self.run, ready=True)
            if (not completion_ready(previous) or not previous['closeout']['complete']
                    or previous.get('next_action') != 'dispatched'
                    or previous['binding']['expected']['issue_number'] != 20
                    or self.recovery.handoff(self.runs[0]) != dict(task=expected)
                    or previous.get('task') != expected):
                self.stop('queue_predecessor_unconfirmed')
        self.recovery.initial_progress(self.task.key, self.task.new_interval())
        self.remaining()

    def remaining(self):
        stopped = self.recovery.progress(self.key + ':stop')
        if stopped is not None:
            raise pilot.PilotStop(stopped['reason'])
        saved = self.recovery.progress(self.key)
        now = pilot._now()
        if (saved is None or saved.get('binding') != self.binding):
            self.stop('queue_packet_changed')
        start = saved.get('start')
        if (saved.get('boot') != self.task.boot or pilot._clock_id() != self.task.boot
                or type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start <= now):
            self.stop('pilot_clock_unconfirmed')
        left = start + self.packet['limits']['total_seconds'] - now
        if left <= 0:
            self.stop('queue_deadline_exceeded')
        try:
            return min(left, self.task.remaining())
        except pilot.PilotStop as error:
            self.stop(str(error))

    def runner_deadline(self):
        now = pilot._now()
        return pilot.RunnerDeadline(self.task.boot, now + self.remaining())

    def begin_ci(self, stage, target=None):
        self.remaining()
        try:
            return self.task.begin_ci(stage, target)
        except pilot.PilotStop as error:
            self.stop(str(error))

    def observe(self, stage, target, read, passed):
        self.remaining()
        try:
            result = self.task.observe(stage, target, read, passed)
        except pilot.PilotStop as error:
            self.stop(str(error))
        self.remaining()
        return result

    def before_role(self, phase):
        self.remaining()
        if phase != 'implement':
            return
        maximum = self.packet['limits']['implementations_per_task'] + self.max_repairs
        for index in range(maximum):
            if self.recovery.reserve_effect(self.task.key + ':implementation:' + str(index),
                                            fingerprint(self.binding)):
                return
        self.stop('repair_budget_exhausted')

    def verify_claim(self, claim):
        if (claim['repo'] != self.repository or claim['number'] != self.number or claim['run_id'] != self.run):
            self.stop('queue_task_changed')

    def expected_task(self):
        return dict(repository=self.repository, issue_number=self.number, run_id=self.run, ready=True)

    def selection(self, selected):
        self.remaining()
        if selected.get('status') == 'selected' and (self.number != 20
                or selected.get('repo') != self.repository or selected.get('number') != 21):
            self.stop('queue_task_limit')
        return selected

    def supervise(self, command):
        """The offline launcher owns a process group; expiry also removes descendants."""
        self.start()
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as process:
            try:
                while True:
                    try:
                        stdout, stderr = process.communicate(timeout=min(1, self.remaining()))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                self.remaining()
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
