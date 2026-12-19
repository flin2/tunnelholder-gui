"""Schedule status observations and maintain the notification baseline."""

import math
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import replace

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from . import commands
from .model import NoObservation, RowKey, Snapshot, changes
from .runner import Result, Run, Runner


def _milliseconds(seconds: float) -> int:
    if not 0 < seconds <= 2_147_483.647:
        raise ValueError("Timer duration must be positive and fit in a Qt timer.")
    return math.ceil(seconds * 1000)


class Poller(QObject):
    polled = Signal(object, list)
    poll_failed = Signal(object)
    woke = Signal()

    def __init__(
        self,
        runner: Runner,
        interval: float = 30.0,
        heartbeat: float = 15.0,
        wall_clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runner = runner
        self._interval = _milliseconds(interval)
        heartbeat_ms = _milliseconds(heartbeat)
        self._wall_clock = wall_clock
        self._last_heartbeat = wall_clock()

        self._run: Run | None = None
        self._pending = False
        self._paused = False
        self._stopped = False
        self._discard_run = False
        self._snapshot: Snapshot | None = None
        self._generation = 0
        self._poll_generation = 0

        self._held: Counter[RowKey] = Counter()
        self._released: dict[RowKey, int] = {}
        self._release_id = 0
        self._poll_release_id = 0
        self._burst_keys: dict[RowKey, float] = {}
        self._poll_burst_keys: set[RowKey] = set()
        self._burst_deadline: float | None = None
        self._burst_interval = self._interval

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

        self._burst_timer = QTimer(self)
        self._burst_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._burst_timer.setSingleShot(True)
        self._burst_timer.timeout.connect(self._end_burst)

        self._heartbeat = QTimer(self)
        self._heartbeat.timeout.connect(self._check_heartbeat)
        self._heartbeat.start(heartbeat_ms)
        self._schedule_ticks()

    @property
    def generation(self) -> int:
        return self._generation

    def request(self, reason: str) -> None:
        """Start a poll, or queue a single follow-up for explicit requests."""
        if self._paused or self._stopped:
            return
        if self._run is None:
            self._start()
        else:
            self._pending = True

    def set_interval(self, seconds: float) -> None:
        self._interval = _milliseconds(seconds)
        if self._burst_deadline is None:
            self._schedule_ticks()

    def burst(
        self, every: float = 5.0, for_: float = 120.0, *, keys: Iterable[RowKey] = ()
    ) -> None:
        """Poll more often after a handoff and mute its keys during the burst."""
        if self._stopped:
            return
        interval = _milliseconds(every)
        duration = _milliseconds(for_)
        if self._burst_expired():
            self._end_burst()
        now = time.monotonic()
        deadline = now + duration / 1000
        for key in keys:
            self._burst_keys[key] = max(deadline, self._burst_keys.get(key, deadline))
            if self._run is not None:
                self._poll_burst_keys.add(key)
        restart_ticks = self._burst_deadline is None or interval != self._burst_interval
        self._burst_interval = interval
        duration = max(duration, self._burst_timer.remainingTime())
        self._burst_deadline = now + duration / 1000
        self._burst_timer.start(duration)
        if restart_ticks:
            self._schedule_ticks()

    def suppress(self, keys: Iterable[RowKey]) -> None:
        """Hold suppressions independently for actions that overlap."""
        for key in set(keys):
            self._held[key] += 1
            self._released.pop(key, None)

    def release(self, keys: Iterable[RowKey]) -> None:
        """Mute each released key through the next post-release observation."""
        for key in set(keys):
            count = self._held[key]
            if count > 1:
                self._held[key] -= 1
            elif count == 1:
                del self._held[key]
                self._release_id += 1
                self._released[key] = self._release_id

    def refresh_pending(self, key: RowKey) -> bool:
        """A released key still needs an observation from a post-release poll."""
        return key in self._released

    def config_changed(self) -> None:
        """Invalidate the baseline for a change observed on disk."""
        self._generation += 1
        self._snapshot = None
        self._held.clear()
        self._released.clear()
        self._burst_keys.clear()
        self._poll_burst_keys.clear()
        self.request("configuration changed")

    def pause(self) -> None:
        """Stop polling while configuration is absent."""
        self._paused = True
        self._timer.stop()
        self._pending = False
        self._snapshot = None
        if self._run is not None:
            self._discard_run = True
            self._run.cancel()

    def resume(self) -> None:
        if not self._paused or self._stopped:
            return
        self._paused = False
        self._schedule_ticks()
        self.request("resumed")

    def shutdown(self) -> None:
        """Stop timers and cancel this poller's run before the runner shuts down."""
        self._stopped = True
        self._heartbeat.stop()
        self._burst_timer.stop()
        self._burst_deadline = None
        self._burst_keys.clear()
        self.pause()

    def _schedule_ticks(self) -> None:
        if not self._paused and not self._stopped:
            interval = (
                self._burst_interval
                if self._burst_deadline is not None
                else self._interval
            )
            self._timer.start(interval)

    def _burst_expired(self) -> bool:
        return (
            self._burst_deadline is not None
            and time.monotonic() >= self._burst_deadline
        )

    def _end_burst(self) -> None:
        self._burst_timer.stop()
        self._burst_deadline = None
        self._burst_keys.clear()
        self._schedule_ticks()

    def _tick(self) -> None:
        if self._burst_expired():
            self._end_burst()
            return
        if self._run is None:
            self.request("timer")

    def _check_heartbeat(self) -> None:
        now = self._wall_clock()
        gap = now - self._last_heartbeat
        self._last_heartbeat = now
        if gap > 60:
            self.woke.emit()
            self.request("wake")

    def _start(self) -> None:
        if self._burst_expired():
            self._end_burst()
        self._discard_run = False
        self._poll_generation = self.generation
        self._poll_release_id = self._release_id
        now = time.monotonic()
        self._poll_burst_keys = {
            key for key, deadline in self._burst_keys.items() if deadline > now
        }
        self._run = self._runner.start(commands.status())
        self._run.finished.connect(self._finished)

    @Slot(object)
    def _finished(self, result: Result) -> None:
        # Requests from signal handlers join the pending poll.
        if not self._discard_run:
            self._report(result)
        self._run = None
        if self._pending:
            self._pending = False
            self.request("pending")

    def _report(self, result: Result) -> None:
        current = self._poll_generation == self.generation
        snapshot = None
        if result.failure is None and result.envelope is not None:
            if result.exit_code in (0, 1):
                try:
                    snapshot = Snapshot.from_envelope(
                        result.envelope, self._wall_clock(), self._poll_generation
                    )
                except NoObservation:
                    pass
                except ValueError as error:
                    result = replace(
                        result,
                        failure="bad-envelope",
                        envelope=None,
                        message=f"TunnelHolder returned invalid status data. {error}",
                    )

        if snapshot is None:
            if current:
                self.poll_failed.emit(result)
            return
        if not current:
            self.polled.emit(snapshot, [])
            return

        suppressed = self._held.keys() | self._released.keys() | self._poll_burst_keys
        suppressed.update(
            row.key
            for row in snapshot.tunnels.values()
            if ("holder", row.holder) in suppressed
        )
        observed_changes = changes(self._snapshot, snapshot, suppressed)
        self._snapshot = snapshot
        self._released = {
            key: release_id
            for key, release_id in self._released.items()
            if release_id > self._poll_release_id
        }
        self.polled.emit(snapshot, observed_changes)
