"""Keep the status item and all menu tracking outside the GUI process."""

import base64
import json
import os
import socket
import subprocess
import sys
from collections import deque
from contextlib import suppress
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import (
    QBuffer,
    QIODevice,
    QObject,
    QTimer,
    Signal,
)
from PySide6.QtNetwork import QLocalSocket

from .mac_dock import make_launcher


def _png(icon, size):
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    icon.pixmap(size).save(buffer, "PNG")
    return base64.b64encode(buffer.data()).decode("ascii")


def _identity(action, snapshot):
    """A click may survive an unchanged poll, never a replacement target."""
    if action.data() is None:
        return ("command", action.text())
    key, operation = action.data()
    key = tuple(key)
    holder = tunnel = None
    if snapshot:
        if key[0] == "tunnel":
            tunnel = snapshot.tunnels.get(key[1:])
        holder = snapshot.holders.get(key[-1])
    return (
        key,
        operation,
        action.property("stale"),
        snapshot.generation if snapshot else None,
        holder,
        tunnel,
    )


class MenuActions:
    """Only send opaque handles. Never accept command strings from the child."""

    def __init__(self):
        self.serial = count(1)
        self.tokens = {}
        self.current = {}

    def render(self, menu, snapshot):
        rows = []
        icons = {}
        tokens = {}
        current = {}
        for action in menu.actions():
            if action.isSeparator():
                rows.append(None)
                continue
            row = {"label": action.text().replace("&&", "&")}
            if not action.icon().isNull():
                image = _png(action.icon(), 32)
                row["icon"] = icons.setdefault(image, len(icons))
            if action.isEnabled():
                identity = _identity(action, snapshot)
                token = self.tokens.get(identity) or next(self.serial)
                tokens[identity] = token
                current[token] = action
                row["token"] = token
            rows.append(row)
        self.tokens, self.current = tokens, current
        return {"rows": rows, "icons": list(icons)}

    def trigger(self, token):
        action = self.current.get(token)
        if action is None or not action.isEnabled():
            return False
        activate = action.data() is not None or action.text() != "Refresh"
        action.trigger()
        return activate


class MacMenu(QObject):
    """One outstanding snapshot, one latest update, bounded helper restarts."""

    messageClicked = Signal()
    stopped = Signal()
    unavailable = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.bindings = MenuActions()
        self.command = []
        self.process = None
        self.channel = QLocalSocket(self)
        self.channel.readyRead.connect(self._read)
        self.channel.bytesWritten.connect(self._close_input_when_drained)
        self.channel.disconnected.connect(self._disconnected)
        self.reap = QTimer(self)
        self.reap.setInterval(50)
        self.reap.timeout.connect(self._check_exit)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self._timeout)
        self.heartbeat = QTimer(self)
        self.heartbeat.setSingleShot(True)
        self.heartbeat.timeout.connect(self._ping)
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.timeout.connect(self._start)
        self.failures = deque()
        self.pending = None
        self.revision = 0
        self.waiting = None
        self.deferred = None
        self.stopping = self.failed = False
        self.directory = None
        self.alerts = None

    def setContextMenu(self, menu):
        self.menu = menu

    def setIcon(self, icon):
        self.icon = _png(icon, 44)

    def setToolTip(self, text):
        self.tooltip = text

    def showMessage(self, title, text, *_):
        # Notification permission and click handling stay with the GUI.
        from .mac_notifications import MacAlerts

        if self.alerts is None:
            self.alerts = MacAlerts.alloc().init()
            self.alerts.clicked = self.messageClicked.emit
        self.alerts.deliver(title, text)

    def show(self):
        from Foundation import NSBundle

        try:
            self.directory = TemporaryDirectory(prefix="th-menu-")
            launcher = make_launcher(
                Path(self.directory.name),
                NSBundle.mainBundle().executablePath(),
                menu=True,
            )
        except OSError:
            self._fallback()
            return
        self.command = [
            str(launcher),
            "-I",
            str(Path(__file__).with_name("mac_menu_helper.py")),
        ]
        self._start()

    def _start(self):
        if self.stopping or self.window._quitting:
            return
        # On macOS QProcess can miss a stopped child's exit if a separate
        # command finishes during the stall. Own just this helper's waitpid
        # through Popen and keep buffered, asynchronous I/O on the Qt thread.
        try:
            parent, child = socket.socketpair()
            with parent, child:
                if not self.channel.setSocketDescriptor(parent.fileno()):
                    raise OSError("Could not attach the menu socket")
                parent.detach()  # Qt owns this endpoint now.
                self.process = subprocess.Popen(
                    self.command,
                    stdin=child,
                    stdout=child,
                    env={**os.environ, "__PYVENV_LAUNCHER__": sys.executable},
                )
        except OSError:
            self._exited()
            return
        self.publish()

    def publish(self):
        if self.failed or self.stopping:
            return
        self.revision += 1
        self.pending = dict(
            self.bindings.render(self.menu, self.window.latest_snapshot),
            revision=self.revision,
            icon=self.icon,
            tooltip=self.tooltip,
        )
        self._send()

    def _send(self):
        if (
            self.stopping
            or not self.pending
            or self.waiting is not None
            or self.process is None
        ):
            return
        self.heartbeat.stop()
        self.waiting = self.pending["revision"]
        self.channel.write(json.dumps(self.pending).encode() + b"\n")
        self.pending = None
        self.deadline.start(15000)

    def _ping(self):
        # Keep checking the common run loop even when status polling is paused.
        self.channel.write(b'{"ping":true}\n')
        self.deadline.start(10000)

    def _read(self):
        while self.channel.canReadLine():
            line = bytes(self.channel.readLine())
            if self.stopping:
                continue
            try:
                event, value = json.loads(line)
            except (ValueError, TypeError):
                continue
            if type(value) is not int:
                continue
            if event == "pong" and self.waiting is None:
                self.deadline.stop()
                self.heartbeat.start(5000)
            elif (
                event == "applying" and value == self.deferred and self.waiting is None
            ):
                self.heartbeat.stop()
                self.waiting = value
                self.deadline.start(15000)
            elif event in ("applied", "deferred") and value == self.waiting:
                self.deferred = value if event == "deferred" else None
                self.deadline.stop()
                self.waiting = None
                self.heartbeat.start(5000)
                self._send()
            elif event == "open":
                self.window._watch_changed()
            elif event == "click":
                self.window._watch_changed()
                if self.bindings.trigger(value) and not self.stopping:
                    self.channel.write(b'{"activate":true}\n')

    def _timeout(self):
        if self.process is not None:
            self.window.log.append("Menu helper stopped responding.")
            self.process.kill()
            self.reap.start()

    def _disconnected(self):
        if self.process is not None:
            self.heartbeat.stop()
            if not self.deadline.isActive():
                self.deadline.start(3000)
            self.reap.start()

    def _check_exit(self):
        if self.process is not None and self.process.poll() is not None:
            self._exited()

    def _exited(self):
        self.process = None
        self.reap.stop()
        self.deadline.stop()
        self.heartbeat.stop()
        self.channel.abort()
        self.deferred = None
        self.waiting = None
        if self.stopping:
            self._finish()
            return
        if self.window._quitting:
            return
        now = monotonic()
        while self.failures and now - self.failures[0] > 300:
            self.failures.popleft()
        self.failures.append(now)
        if len(self.failures) >= 3:
            self._fallback()
        else:
            self.window.log.append("Restarting the menu helper.")
            self.retry.start(1000 * len(self.failures))

    def _fallback(self):
        self.failed = True
        self.window.log.append("Menu helper unavailable. Using the window only.")
        self.unavailable.emit()

    def hide(self):
        self.stopping = True
        self.heartbeat.stop()
        self.retry.stop()
        if self.process is None:
            self._finish()
        else:
            self.deadline.start(3000)
            self._close_input_when_drained()
            self.reap.start()

    def _close_input_when_drained(self):
        # Deliver EOF after the last update but keep reading its acknowledgement.
        # Closing both directions here breaks an in-flight helper write.
        if not self.stopping or self.channel.bytesToWrite():
            return
        fd = self.channel.socketDescriptor()
        if fd >= 0:
            with (
                suppress(OSError),
                socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as sock,
            ):
                sock.shutdown(socket.SHUT_WR)

    def _finish(self):
        if self.directory:
            with suppress(OSError):
                self.directory.cleanup()
            self.directory = None
        self.stopped.emit()
