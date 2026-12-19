"""Show name-only notifications for changes reported by the poller."""

import re
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QDeadlineTimer, QObject, QProcess, QTimer, Slot
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from ..commands import _name
from ..model import Change, HolderKey, Snapshot, TunnelKey

if TYPE_CHECKING:
    from .main import DesktopWindow

_MAX_NAMES = 3
_MAX_PENDING = 8
_DURATION = 10_000


@dataclass
class _Alert:
    generation: int
    key: TunnelKey | HolderKey | None
    text: str


def _linux_desktop() -> bool:
    return sys.platform == "linux" and QApplication.platformName() in {
        "xcb",
        "wayland",
        "wayland-egl",
    }


def _notify_send(parent: "Notifications") -> str | None:
    program = shutil.which("notify-send")
    if not program:
        return None
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusServiceWatcher
    except ImportError:
        return None
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return None

    # A replacement notification server can reuse the old server's IDs.
    watcher = QDBusServiceWatcher(
        "org.freedesktop.Notifications",
        bus,
        QDBusServiceWatcher.WatchModeFlag.WatchForOwnerChange,
        parent,
    )
    watcher.serviceOwnerChanged.connect(parent._owner_changed)
    return program


def _message(change: Change) -> str:
    key = change.key
    name = _name(key[1])
    if key[0] == "tunnel":
        return f"Tunnel {name} on {_name(key[2])} is {change.new}."
    return f"Holder {name} is {change.new}."


class Notifications(QObject):
    def __init__(self, window: "DesktopWindow") -> None:
        super().__init__(window)
        self._window = window
        self._target: _Alert | None = None
        self._pending: dict[QProcess, _Alert] = {}
        window.poller.polled.connect(self._polled)
        window.actions.targets_changed.connect(self._targets_changed)
        self._program = None
        if window.tray is not None:
            if _linux_desktop():
                # Qt 6.8 can emit messageClicked for another application's alert.
                self._program = _notify_send(self)
                window.quit_finished.connect(self._shutdown)
            else:
                window.tray.messageClicked.connect(self._clicked)

    def _alerts(self):
        if self._target is not None:
            yield self._target
        yield from self._pending.values()

    @Slot(bool)
    def _targets_changed(self, current: bool) -> None:
        if not current:
            for alert in self._alerts():
                if alert.generation != self._window.poller.generation:
                    alert.key = None

    @Slot(object, list)
    def _polled(self, snapshot: Snapshot, changes: list[Change]) -> None:
        window = self._window
        if window._quitting or snapshot.generation != window.poller.generation:
            return
        for alert in self._alerts():
            if alert.key not in window._controls:
                alert.key = None
        if not changes or not window.settings.notifications_enabled:
            return

        # A status result can arrive before the watcher delivers an observed save.
        window._watch_changed()
        if snapshot.generation != window.poller.generation:
            return

        messages = []
        first = None
        for change in changes:
            try:
                message = _message(change)
            except ValueError:
                # A malformed name could contain host or user information.
                continue
            if first is None:
                first = change.key
            messages.append(message)
        if first is None:
            return

        if window.tray is None:
            window._highlight_notification(first)
            QApplication.alert(window)
            return

        lines = messages[:_MAX_NAMES]
        if len(messages) > _MAX_NAMES:
            lines.append(f"And {len(messages) - _MAX_NAMES} more.")
        alert = _Alert(snapshot.generation, first, "\n".join(lines))
        if self._program and len(self._pending) < _MAX_PENDING:
            self._send(alert)
        else:
            self._tray_message(alert)

    def _tray_message(self, alert: _Alert) -> None:
        window = self._window
        if (
            window._quitting
            or alert.key is None
            or not window.settings.notifications_enabled
        ):
            return
        self._target = alert
        window.tray.showMessage(
            "TunnelHolder", alert.text, QSystemTrayIcon.MessageIcon.Warning, _DURATION
        )

    def _send(self, alert: _Alert) -> None:
        process = QProcess(self)
        self._pending[process] = alert
        process.setStandardInputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        process.errorOccurred.connect(self._error)
        process.finished.connect(self._finished)
        # Some servers ignore expiry or never tell the client an alert closed.
        timeout = QTimer(process)
        timeout.setSingleShot(True)
        timeout.timeout.connect(process.kill)
        timeout.start(3 * _DURATION)
        process.start(
            self._program,
            [
                "--app-name=TunnelHolder",
                "--urgency=normal",
                f"--expire-time={_DURATION}",
                "--action=default=Open TunnelHolder",
                "--print-id",
                "--",
                "TunnelHolder",
                alert.text,
            ],
        )

    @Slot(str, str, str)
    def _owner_changed(self, _service: str, previous: str, _current: str) -> None:
        if previous:
            self._cancel_pending()

    @Slot()
    def _cancel_pending(self) -> None:
        self._target = None
        pending, self._pending = self._pending, {}
        for process in pending:
            process.kill()

    @Slot()
    def _shutdown(self) -> None:
        # The event loop exits after this signal. Reap all clients on one deadline.
        self._cancel_pending()
        deadline = QDeadlineTimer(500)
        for process in self.findChildren(QProcess):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.waitForFinished(deadline.remainingTime())

    def _error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            process = self.sender()
            process.deleteLater()
            if alert := self._pending.pop(process, None):
                self._tray_message(alert)

    def _finished(self, code: int, status: QProcess.ExitStatus) -> None:
        process = self.sender()
        process.deleteLater()
        alert = self._pending.pop(process, None)
        if alert is None or status != QProcess.ExitStatus.NormalExit:
            return
        output = bytes(process.readAllStandardOutput()).strip()
        # Without actions, notify-send can report failure despite returning an ID.
        if code and output in (b"", b"0"):
            self._tray_message(alert)
        elif not code and re.fullmatch(rb"[1-9][0-9]*\ndefault", output):
            self._open(alert)

    @Slot()
    def _clicked(self) -> None:
        if self._target is not None:
            self._open(self._target)

    def _open(self, alert: _Alert) -> None:
        window = self._window
        if window._quitting:
            return
        # A click can arrive before the watcher delivers an observed save.
        window._watch_changed()
        window.focus_row(
            alert.key if alert.generation == window.poller.generation else None
        )
