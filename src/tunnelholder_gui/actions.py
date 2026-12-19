"""Choose row controls and coordinate their CLI and terminal actions."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from os import PathLike
from threading import Event, Thread

from packaging.version import Version
from PySide6.QtCore import QObject, Qt, Signal, Slot

from . import commands, handoff
from .commands import Invocation
from .model import Holder, Key, Route, RowKey, Snapshot, Tunnel
from .poller import Poller
from .runner import Result, Run, Runner

_Row = Holder | Key | Route | Tunnel
_UNAVAILABLE = "status unavailable"
_UNSUPPORTED = "not supported by this version"
_CANNOT_HAND_OFF = ("not-installed", "version-unsupported")


@dataclass(frozen=True)
class Button:
    id: str
    label: str
    terminal_only: bool = False
    emphasized: bool = False
    in_details: bool = False


@dataclass(frozen=True)
class RowControls:
    buttons: tuple[Button, ...] = ()
    note: str | None = None


def buttons(snapshot: Snapshot) -> dict[RowKey, RowControls]:
    """Return the controls for the last observation, independent of progress."""
    rows = (
        *snapshot.tunnels.values(),
        *snapshot.holders.values(),
        *snapshot.routes.values(),
        *snapshot.keys.values(),
    )
    return {row.key: _controls(row, snapshot) for row in rows}


def _older_holder(row: Holder, version: str) -> bool:
    if row.kind not in ("ssh", "lima") or not row.version:
        return False
    try:
        return Version(row.version) < Version(version)
    except ValueError:
        return False


def _controls(row: _Row, snapshot: Snapshot) -> RowControls:
    if isinstance(row, Tunnel):
        return _tunnel_controls(row, snapshot.holders.get(row.holder))
    if isinstance(row, Holder):
        older = _older_holder(row, snapshot.version)
        if row.state == "running":
            controls = (Button("stop", "Stop"),) if row.kind == "lima" else ()
            if older:
                controls += (Button("update", "Update", in_details=True),)
            return RowControls(controls)
        why = Button("why", "Why?")
        if row.state == "mismatch" and older:
            return RowControls((why, Button("update", "Update", emphasized=True)))
        if row.kind == "lima" and row.state == "stopped":
            return RowControls((Button("start", "Start"), why))
        return RowControls((why,), _UNAVAILABLE)
    if isinstance(row, Route):
        toggle = (
            Button("close", "Close")
            if row.connection == "open"
            else Button("open", "Open")
        )
        return RowControls(
            (
                toggle,
                Button("ssh", "SSH in terminal", True),
                Button("copy-alias", "Copy alias"),
            )
        )
    if row.authorized:
        return RowControls((Button("lock", "Lock"),))
    return RowControls((Button("unlock", "Unlock in terminal", True),))


def _tunnel_controls(row: Tunnel, holder: Holder | None) -> RowControls:
    if row.kind not in ("anyconnect", "globalprotect", "tailscale"):
        return RowControls(note=_UNSUPPORTED)
    if holder is None or holder.state != "running" or row.state == "unknown":
        return RowControls(note=_UNAVAILABLE)
    if row.kind == "tailscale":
        if holder.kind in ("ssh", "local"):
            return RowControls(note="managed on the holder")
        if holder.kind != "lima":
            return RowControls(note=_UNSUPPORTED)
    if row.state == "down":
        return RowControls((Button("up", "Connect"),))
    disconnect = Button("down", "Disconnect")
    if row.kind == "tailscale":
        return RowControls((disconnect,))
    reconnect = Button("reconnect", "Reconnect", emphasized=row.state == "degraded")
    return RowControls((reconnect, disconnect))


def _row(snapshot: Snapshot, key: RowKey) -> _Row | None:
    match key:
        case ("tunnel", name, holder):
            return snapshot.tunnels.get((name, holder))
        case ("holder", name):
            return snapshot.holders.get(name)
        case ("route", alias):
            return snapshot.routes.get(alias)
        case ("key", name):
            return snapshot.keys.get(name)
    return None


def _invocation(row: _Row, button: Button) -> Invocation | None:
    if isinstance(row, Tunnel):
        if button.id == "down":
            return commands.tunnel_down(row.name, row.holder)
        return commands.tunnel_up(
            row.name, row.holder, replace=button.id == "reconnect"
        )
    if isinstance(row, Holder):
        if button.id == "why":
            return commands.check((row.name,), no_login=True)
        if button.id == "update":
            return commands.holder_update(row.name)
        if button.id == "start":
            return commands.holder_start(row.name)
        return commands.holder_stop(row.name)
    if isinstance(row, Route):
        if button.id == "open":
            return commands.master_up(row.alias)
        if button.id == "close":
            return commands.master_down(row.alias)
        if button.id == "ssh":
            return commands.ssh(row.alias)
        return None
    if button.id == "lock":
        return commands.key_lock(row.name)
    return commands.key_unlock(row.name)


class Actions(QObject):
    """Run one action per row, using targets from the current configuration.

    Bind deferred clicks to the displayed snapshot's generation and the button's ID.

    Pass the invocation from finished back to identify a pending terminal offer.

    handoff_finished carries copyable text on failure or None on success.
    """

    busy_changed = Signal(object, bool)
    targets_changed = Signal(bool)
    finished = Signal(object, str, object, object)
    handoff_finished = Signal(object, str, object)
    _launch_finished = Signal(object, str, int, object, object)

    def __init__(
        self,
        runner: Runner,
        poller: Poller,
        config_path_provider: Callable[[], str | PathLike[str] | None],
        terminal_provider: Callable[[], handoff.Terminal | None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runner = runner
        self._poller = poller
        self._config_path = config_path_provider
        self._terminal = terminal_provider
        self._snapshot: Snapshot | None = None
        self._updating: set[str] = set()
        self._runs: dict[RowKey, Run] = {}
        self._refreshing: set[RowKey] = set()
        self._launches: dict[RowKey, Event] = {}
        self._offers: dict[RowKey, tuple[str, Invocation]] = {}
        poller.polled.connect(self._observed)
        poller.poll_failed.connect(self._poll_failed)
        self._launch_finished.connect(
            self._launched, Qt.ConnectionType.QueuedConnection
        )

    def targets_valid(self) -> bool:
        return (
            self._snapshot is not None
            and self._snapshot.generation == self._poller.generation
        )

    def config_changed(self) -> None:
        """Invalidate controls and terminal offers when the watcher sees a save."""
        self._invalidate()
        self._poller.config_changed()
        self.targets_changed.emit(False)

    def busy(self, key: RowKey) -> bool:
        return key in self._runs or key in self._launches

    def refresh_pending(self, key: RowKey) -> bool:
        """Disable state-dependent controls until the next post-action poll."""
        return key in self._refreshing or (
            key[0] == "tunnel" and ("holder", key[2]) in self._refreshing
        )

    def update_conflict(self, key: RowKey, operation: str) -> bool:
        if key[0] == "tunnel":
            return key[2] in self._updating
        return operation == "update" and any(
            k[0] == "tunnel" and k[2] == key[1]
            for k in (*self._runs, *self._launches, *self._refreshing)
        )

    def cancellable(self, key: RowKey) -> bool:
        """A CLI run has a process group that Cancel can signal."""
        return key in self._runs

    def cancel(self, key: RowKey) -> None:
        if (run := self._runs.get(key)) is not None:
            run.cancel()

    def run(
        self, key: RowKey, button_id: str, *, generation: int | None = None
    ) -> Run | None:
        """Start the displayed CLI action. Pass its generation for deferred clicks."""
        selection = self._selection(key, button_id, generation)
        if selection is None or selection[1].terminal_only:
            return None
        invocation = _invocation(*selection)
        if invocation is None:
            return None
        generation = self._poller.generation
        self._offers.pop(key, None)
        affected = self._affected_keys(selection[0])
        if not invocation.read_only:
            self._poller.suppress(affected)
        run = self._runner.start(invocation)
        self._runs[key] = run
        if button_id == "update":
            self._updating.add(key[1])
        run.finished.connect(
            lambda result: self._run_finished(
                key, button_id, generation, affected, result
            )
        )
        self.busy_changed.emit(key, True)
        return run

    def copy_alias(self, key: RowKey, *, generation: int | None = None) -> str | None:
        """Return a displayed alias for the window to copy."""
        selection = self._selection(key, "copy-alias", generation)
        if selection is not None and isinstance(selection[0], Route):
            return selection[0].alias
        return None

    def run_in_terminal(
        self,
        key: RowKey,
        button_id: str,
        *,
        generation: int | None = None,
        offer: Invocation | None = None,
    ) -> bool:
        """Queue a launch. Pass the offer object for a failure's terminal button."""
        selection = self._selection(key, button_id, generation)
        if selection is None:
            return False
        pending = self._offers.get(key)
        if pending is not None and pending[0] == button_id:
            invocation = pending[1]
            if offer is not None and offer is not invocation:
                return False
        else:
            if offer is not None or not selection[1].terminal_only:
                return False
            invocation = _invocation(*selection)

        if invocation is None:
            return False
        generation = self._poller.generation
        affected = self._affected_keys(selection[0])
        if invocation.name == "ssh":
            command = handoff.ssh_command(key[1])
        else:
            config_path = self._config_path()
            if config_path is None:
                return False
            command = handoff.terminal_command(invocation, config_path)
        terminal = self._terminal()
        if not self._ready(generation) or self.busy(key):
            return False
        invalidated = Event()
        self._launches[key] = invalidated
        self.busy_changed.emit(key, True)

        def launch() -> None:
            copy_text = None
            if not invalidated.is_set():
                try:
                    handoff.launch(command, terminal)
                except handoff.HandoffUnavailable as error:
                    copy_text = error.text
            # The GUI may close while osascript is returning.
            with suppress(RuntimeError):
                self._launch_finished.emit(
                    key, button_id, generation, affected, copy_text
                )

        Thread(target=launch, daemon=True).start()
        return True

    def _affected_keys(self, row: _Row) -> tuple[RowKey, ...]:
        # Tailscale names on one Lima holder share a daemon.
        if isinstance(row, Tunnel) and row.kind == "tailscale":
            assert self._snapshot is not None
            return tuple(
                tunnel.key
                for tunnel in self._snapshot.tunnels.values()
                if tunnel.kind == "tailscale" and tunnel.holder == row.holder
            )
        return (row.key,)

    def _ready(self, generation: int | None) -> bool:
        return self.targets_valid() and (
            generation is None or generation == self._poller.generation
        )

    def _selection(
        self, key: RowKey, button_id: str, generation: int | None
    ) -> tuple[_Row, Button] | None:
        snapshot = self._snapshot
        if snapshot is None or not self._ready(generation) or self.busy(key):
            return None
        if self.update_conflict(key, button_id):
            return None
        if self.refresh_pending(key) and button_id not in ("why", "ssh", "copy-alias"):
            return None
        if (row := _row(snapshot, key)) is not None:
            for button in _controls(row, snapshot).buttons:
                if button.id == button_id:
                    return row, button
        return None

    def _invalidate(self) -> None:
        self._snapshot = None
        self._offers.clear()
        self._refreshing.clear()
        for run in self._runs.values():
            if run.pid == 0:
                run.cancel()
        for launch in self._launches.values():
            launch.set()

    @Slot(object, list)
    def _observed(self, snapshot: Snapshot, _changes: list) -> None:
        if snapshot.generation != self._poller.generation:
            return
        was_valid = self.targets_valid()
        self._snapshot = snapshot
        self._refreshing = {
            key for key in self._refreshing if self._poller.refresh_pending(key)
        }
        self._offers = {
            key: offer
            for key, offer in self._offers.items()
            if (row := _row(snapshot, key)) is not None
            and any(b.id == offer[0] for b in _controls(row, snapshot).buttons)
        }
        if not was_valid:
            self.targets_changed.emit(True)

    @Slot(object)
    def _poll_failed(self, result: Result) -> None:
        if result.failure in _CANNOT_HAND_OFF and self.targets_valid():
            self._invalidate()
            self.targets_changed.emit(False)

    def _run_finished(
        self,
        key: RowKey,
        button_id: str,
        generation: int,
        affected: tuple[RowKey, ...],
        result: Result,
    ) -> None:
        del self._runs[key]
        if button_id == "update":
            self._updating.discard(key[1])
        if not result.invocation.read_only and generation == self._poller.generation:
            self._poller.release(affected)
            # Provisioning can succeed before a later step of the update fails.
            if result.ok or button_id == "update":
                self._refreshing.update(affected)
        pending = None
        if (
            not result.ok
            and button_id != "update"
            and not result.invocation.read_only
            and result.failure not in _CANNOT_HAND_OFF
            and self._selection(key, button_id, generation) is not None
        ):
            pending = (button_id, result.invocation)
            self._offers[key] = pending
        self._poller.request("action finished")
        self.busy_changed.emit(key, False)
        terminal_offer = (
            pending[1] if pending and self._offers.get(key) is pending else None
        )
        self.finished.emit(key, button_id, result, terminal_offer)

    @Slot(object, str, int, object, object)
    def _launched(
        self,
        key: RowKey,
        button_id: str,
        generation: int,
        affected: tuple[RowKey, ...],
        copy_text: str | None,
    ) -> None:
        invalidated = self._launches.pop(key)
        current = not invalidated.is_set() and self._ready(generation)
        if current and copy_text is None:
            pending = self._offers.get(key)
            if pending is not None and pending[0] == button_id:
                del self._offers[key]
            self._poller.burst(keys=affected)
        self.busy_changed.emit(key, False)
        if current and self._ready(generation):
            self.handoff_finished.emit(key, button_id, copy_text)
