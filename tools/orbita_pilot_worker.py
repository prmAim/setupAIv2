"""Time limits for one operator-launched Orbita worker in a dedicated Linux PID namespace."""
import argparse
import json
import math
import os
from pathlib import Path
from dataclasses import dataclass
import re
import subprocess
import time

from tools.cycle_recovery import Recovery, canonical

RUN_SECONDS = 3600
CI_SECONDS = 1800
MAX_REPAIRS = 2
_WORKER_ENV = 'SETUPAIV2_ORBITA_WORKER'


class PilotStop(RuntimeError):
    """Stable reason safe for the checkpoint."""


def _now():
    # Includes suspend, is shared across worker restarts and ignores NTP corrections.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _clock_id():
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    # Only compare absolute boottime readings across identical Linux clock domains.
    offsets = Path('/proc/self/timens_offsets')
    offset = next(line.split()[1:] for line in offsets.read_text().splitlines()
                  if line.split()[0] == 'boottime') if offsets.exists() else ['0', '0']
    return ':'.join([boot, *offset])


@dataclass(frozen=True)
class RunnerDeadline:
    clock_id: str
    expires: float

    @classmethod
    def after(cls, seconds):
        return cls(_clock_id(), _now() + seconds)

    def timeout(self, maximum):
        if self.clock_id != _clock_id() or not math.isfinite(self.expires):
            raise PilotStop('pilot_clock_unconfirmed')
        left = self.expires - _now()
        if left <= 0:
            raise PilotStop('pilot_deadline_exceeded')
        return min(maximum, left)


def broker_command(args, *, deadline, timeout, cleanup=False, check=True, capture_output=False, **kwargs):
    """Recheck BOOTTIME after wake; cleanup retains its own independent timeout."""
    if cleanup or deadline is None:
        return subprocess.run(args, timeout=timeout, check=check, capture_output=capture_output, **kwargs)
    limit = _now() + deadline.timeout(timeout)
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(args, **kwargs) as process:
        try:
            while True:
                left = deadline.timeout(limit - _now())
                if left <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(1, left))
                    break
                except subprocess.TimeoutExpired:
                    continue
            result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
            if check:
                result.check_returncode()
            deadline.timeout(timeout)
            return result
        finally:
            if process.poll() is None:
                process.kill()


def ci_remaining_seconds(ci, start, now):
    if ci is None:
        return CI_SECONDS
    used, since = ci['used'], ci['since']
    if not 0 <= used < CI_SECONDS or not math.isfinite(used):
        raise PilotStop('ci_deadline_exceeded')
    if since is not None and not start <= since <= now:
        raise PilotStop('pilot_clock_unconfirmed')
    return CI_SECONDS - used - (now - since if since is not None else 0)


class PilotWindow:
    def __init__(self, recovery, run, *, run_seconds=None):
        if not re.fullmatch('[a-f0-9]{32}', run):
            raise ValueError('invalid_run')
        self.recovery = recovery
        self._run_seconds = run_seconds
        self.key = 'orbita-window:' + run
        self.boot = _clock_id()
        self.worker = canonical([str(Path(recovery.path).resolve()), run])

    @property
    def run_seconds(self):
        # Keep legacy probes' current policy; queues supply a validated packet limit.
        return RUN_SECONDS if self._run_seconds is None else self._run_seconds

    def new_interval(self):
        return dict(boot=self.boot, start=_now())

    def start(self):
        if self.recovery.initial_progress('orbita-pilot:worker', self.worker) != self.worker:
            raise PilotStop('pilot_run_changed')
        self.recovery.initial_progress(self.key, self.new_interval())

    def remaining(self):
        state = self.recovery.progress(self.key)
        if state is None or state.get('boot') != self.boot:
            raise PilotStop('pilot_clock_unconfirmed')
        start, now = state.get('start'), _now()
        if type(start) not in (float, int) or not 0 <= start <= now:
            raise PilotStop('pilot_clock_unconfirmed')
        ci = self.recovery.progress(self.key + ':ci')
        now = _now()
        remaining = start + self.run_seconds - now
        if remaining <= 0:
            raise PilotStop('pilot_deadline_exceeded')
        if ci is not None:
            ci_remaining = ci_remaining_seconds(ci, start, now)
            if ci['since'] is not None:
                if ci_remaining <= 0:
                    raise PilotStop('ci_deadline_exceeded')
                remaining = min(remaining, ci_remaining)
        return remaining

    def runner_deadline(self):
        self.remaining()
        start = self.recovery.progress(self.key)['start']
        return RunnerDeadline(self.boot, start + self.run_seconds)

    def begin_ci(self, stage, target=None):
        """Persist the wait before the write that can trigger CI, including an unconfirmed write."""
        self.remaining()
        key = self.key + ':ci'
        state = self.recovery.progress(key) or dict(used=0, since=None, targets={})
        if state.get('active') not in (None, stage):
            raise PilotStop('pilot_ci_stage_changed')
        state['active'] = stage
        if target is not None:
            if state['targets'].get(stage, target) != target:
                raise PilotStop('pilot_ci_target_changed')
            state['targets'][stage] = target
        if state['since'] is None:
            state['since'] = _now()
        self.recovery.progress(key, state)
        self.remaining()
        return state

    def observe(self, stage, target, read, passed):
        state = self.begin_ci(stage, target)
        result = read()
        if passed(result):
            used = state['used'] + (_now() - state['since'])
            if used >= CI_SECONDS:
                raise PilotStop('ci_deadline_exceeded')
            self.remaining()
            self.recovery.progress(self.key + ':ci', state | dict(used=used, since=None, active=None))
        self.remaining()
        return result

    @classmethod
    def for_controller(cls, recovery, run):
        window = cls(recovery, run)
        if os.environ.get(_WORKER_ENV) != window.worker:
            raise PilotStop('pilot_worker_required')
        window.remaining()
        return window


def supervise(window, command):
    """PID 1 owns the dedicated container. Its exit also terminates remaining descendants."""
    window.start()
    window.remaining()
    process = subprocess.Popen(command, env=os.environ | {_WORKER_ENV: window.worker})
    try:
        while True:
            remaining = window.remaining()
            try:
                status = process.wait(timeout=min(1, remaining))
            except subprocess.TimeoutExpired:
                continue
            window.remaining()
            return status
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('run')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if os.getpid() != 1 or not args.command:
        parser.error('use as PID 1 of the dedicated pilot container with an operator-supplied worker command')
    window = PilotWindow(Recovery(args.database), args.run)
    try:
        return supervise(window, args.command)
    except PilotStop as exc:
        window.recovery.progress(window.key + ':stop', dict(reason=str(exc)))
        print(json.dumps(dict(next_action='stop', stop_reason=str(exc))), flush=True)
        return 124


if __name__ == '__main__':
    raise SystemExit(main())
