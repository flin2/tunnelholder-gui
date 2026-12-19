"""Run the parent protocol with ordinary Qt menus and expendable child processes."""

import os
import runpy
import signal
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QProcess
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMenu, QWidget

from tunnelholder_gui.model import Holder, Tunnel
from tunnelholder_gui.ui.mac_menu import MacMenu, MenuActions


def test_handles_follow_current_target_not_index_or_label(qapp):
    bindings = MenuActions()
    menu = QMenu()
    calls = []
    sample = SimpleNamespace(
        generation=1,
        holders={
            name: Holder(name, "lima", "running", "1") for name in ("east", "west")
        },
        tunnels={
            ("campus", name): Tunnel("campus", "anyconnect", name, "up", "first")
            for name in ("east", "west")
        },
    )

    def render(names=("east", "west"), operation="down"):
        menu.clear()
        for name in names:
            action = menu.addAction("campus")
            action.setData((("tunnel", "campus", name), operation))
            action.triggered.connect(
                lambda checked=False, n=name: calls.append((n, operation))
            )
        menu.addSeparator()
        menu.addAction("Quit").triggered.connect(lambda: calls.append("quit"))
        return bindings.render(menu, sample)["rows"]

    east, west, _, quit_row = render()
    render(("west", "east"))
    bindings.trigger(west["token"])
    assert calls == [("west", "down")]
    sample.tunnels["campus", "east"] = replace(
        sample.tunnels["campus", "east"], since="second"
    )
    render()
    bindings.trigger(east["token"])
    render(operation="up")
    bindings.trigger(west["token"])
    render()
    bindings.trigger(west["token"])
    old = render()[0]["token"]
    sample.generation += 1
    render()
    bindings.trigger(old)
    bindings.trigger(quit_row["token"])
    assert calls == [("west", "down"), "quit"]


@pytest.fixture
def bridge(qtbot):
    window = QWidget()
    # Keep the parent alive until its helper has been reaped in teardown.
    window.log = Mock()
    window.latest_snapshot = None
    window._quitting = False
    tray = MacMenu(window)
    menu = QMenu(window)
    menu.addAction("Refresh")
    tray.setContextMenu(menu)
    tray.setToolTip("test")
    tray.setIcon(QIcon())
    try:
        yield tray
    finally:
        if tray.process is not None:
            with qtbot.waitSignal(tray.stopped, timeout=5000):
                tray.hide()
        tray.retry.stop()
        window.deleteLater()


def test_deferred_ack_coalesces_updates_and_quit_reaps_child(bridge, qtbot):
    bridge.command = [
        sys.executable,
        "-I",
        "-c",
        """
import sys,json
for line in sys.stdin:
    revision=json.loads(line)["revision"]
    print(json.dumps(["deferred",revision]),flush=True)
""",
    ]
    bridge._start()
    child = bridge.process
    bridge.publish()
    bridge.publish()
    assert bridge.waiting == 1 and bridge.pending["revision"] == 3
    qtbot.waitUntil(lambda: bridge.waiting is None)
    assert bridge.pending is None and not bridge.deadline.isActive()
    with qtbot.waitSignal(bridge.stopped, timeout=5000):
        bridge.hide()
    assert child.returncode == 0


def test_unresponsive_helper_has_bounded_recovery(bridge, qtbot):
    bridge.command = [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
    bridge._start()
    for attempt in range(3):
        qtbot.waitUntil(lambda: bridge.process is not None)
        bridge.deadline.start(20)
        qtbot.waitUntil(lambda n=attempt: len(bridge.failures) == n + 1)
        if attempt < 2:
            assert bridge.retry.isActive()
            bridge.retry.start(1)
    assert bridge.failed and not bridge.retry.isActive()
    with qtbot.waitSignal(bridge.stopped):
        bridge.hide()


def test_quit_during_restart_cancels_retry(bridge, qtbot):
    bridge.command = [sys.executable, "-I", "-c", "pass"]
    bridge._start()
    qtbot.waitUntil(bridge.retry.isActive)
    with qtbot.waitSignal(bridge.stopped):
        bridge.hide()
    assert not bridge.retry.isActive()


@pytest.mark.parametrize("ack", ["applied", "deferred"])
def test_idle_heartbeat_checks_liveness_without_replacing_menu(bridge, qtbot, ack):
    bridge.command = [
        sys.executable,
        "-I",
        "-c",
        """
import json, sys
update = json.loads(input())
print(json.dumps([sys.argv[1], update["revision"]]), flush=True)
assert json.loads(input()) == {"ping": True}
print('["pong", 0]', flush=True)
assert json.loads(input()) == {"ping": True}
if sys.argv[1] == "deferred":
    print(json.dumps(["applying", update["revision"]]), flush=True)
    print('["pong", 0]', flush=True)
sys.stdin.read()
""",
        ack,
    ]
    bridge._start()
    qtbot.waitUntil(bridge.heartbeat.isActive)
    bridge.heartbeat.start(1)
    qtbot.waitUntil(lambda: bridge.heartbeat.remainingTime() > 1000)
    assert bridge.revision == 1 and not bridge.deadline.isActive()
    bridge.heartbeat.start(1)
    if ack == "deferred":
        qtbot.waitUntil(lambda: bridge.waiting == 1)
    qtbot.waitUntil(bridge.deadline.isActive)
    bridge.deadline.start(1)
    qtbot.waitUntil(bridge.retry.isActive)
    assert not bridge.heartbeat.isActive()


def test_tracking_helper_answers_ping_and_activates_only_on_acceptance(
    monkeypatch, capsys
):
    class Object:
        def __init_subclass__(cls, **kwargs):
            pass

    objc = Mock(
        IBAction=lambda method: method, typedSelector=lambda sig: lambda method: method
    )
    monkeypatch.setitem(sys.modules, "objc", objc)
    monkeypatch.setitem(sys.modules, "AppKit", Mock())
    monkeypatch.setitem(sys.modules, "Foundation", Mock(NSObject=Object))
    helper = runpy.run_module("tunnelholder_gui.ui.mac_menu_helper")
    owner = helper["TunnelHolderMenu"]()
    owner.activate_parent = Mock()
    owner.tracking = True
    owner.buffer = bytearray()
    owner.pipe = Mock()
    owner.pending = {"revision": 2}
    sender = Mock()
    sender.tag.return_value = 1
    owner.choose_(sender)
    owner.activate_parent.assert_not_called()
    notification = Mock()
    data = notification.userInfo.return_value = {}
    key = helper["NSFileHandleNotificationDataItem"]
    data[key] = b'{"ping":true}\n{"activate":true}\n'
    owner.received_(notification)
    owner.activate_parent.assert_called_once_with()
    assert capsys.readouterr().out.splitlines() == ['["click", 1]', '["pong", 0]']
    assert owner.pending == {"revision": 2}
    owner.pipe.readInBackgroundAndNotifyForModes_.assert_called_once_with(
        [helper["NSRunLoopCommonModes"]]
    )


def test_application_quit_waits_for_window_and_helper():
    script = """
from PySide6.QtCore import QEvent, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget
from tunnelholder_gui.ui import main

events = []

class Window(QWidget):
    quit_finished = Signal()

    def __init__(self):
        super().__init__()
        self.tray = main.MacMenu(self)
        QApplication.setQuitOnLastWindowClosed(False)
        self.quit_finished.connect(self.drain)
        self.tray.stopped.connect(lambda: events.append("stopped"))
        QTimer.singleShot(0, self.request)

    def _quit_from_tray(self):
        events.append("request")

    def request(self):
        def quit_event():
            event = QEvent(QEvent.Type.Quit)
            QApplication.sendEvent(QApplication.instance(), event)
            events.append(event.isAccepted())
        quit_event()
        self.hide()
        quit_event()
        QTimer.singleShot(0, self.quit_finished.emit)

    def drain(self):
        events.append("finished")
        QApplication.sendEvent(QApplication.instance(), QEvent(QEvent.Type.Quit))
        QTimer.singleShot(0, self.tray.hide)

main.DesktopWindow = Window
main.read_settings = main.Settings
assert main.run([]) == 0
expected = ["request", False, "request", False, "finished", "request", "stopped"]
assert events == expected, events
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_retry_during_cli_shutdown_does_not_start_helper(bridge, qtbot):
    bridge.command = [sys.executable, "-I", "-c", "pass"]
    bridge._start()
    qtbot.waitUntil(bridge.retry.isActive)
    bridge.window._quitting = True
    with qtbot.waitSignal(bridge.retry.timeout):
        bridge.retry.start(1)
    assert bridge.process is None
    with qtbot.waitSignal(bridge.stopped):
        bridge.hide()


def test_quit_during_startup_closes_the_pipe_and_reaps_the_child(bridge, qtbot):
    bridge.command = [sys.executable, "-I", "-c", "import sys; sys.stdin.read()"]
    bridge._start()
    child = bridge.process
    with qtbot.waitSignal(bridge.stopped, timeout=5000):
        bridge.hide()
    assert bridge.process is None
    assert child.returncode == 0
    assert not bridge.retry.isActive() and not bridge.heartbeat.isActive()


@pytest.mark.parametrize("quitting", [False, True])
def test_stopped_helper_reaped_after_another_command_exits(bridge, qtbot, quitting):
    bridge.command = [sys.executable, "-I", "-c", "import sys; sys.stdin.read()"]
    bridge._start()
    child = bridge.process
    os.kill(child.pid, signal.SIGSTOP)
    qtbot.waitUntil(
        lambda: os.waitpid(child.pid, os.WUNTRACED | os.WNOHANG)[0] == child.pid
    )
    peer = QProcess()
    with qtbot.waitSignal(peer.finished, timeout=5000):
        peer.start(sys.executable, ["-I", "-c", "pass"])
    assert peer.exitCode() == 0
    if quitting:
        bridge.hide()
    bridge.deadline.start(1)
    qtbot.waitUntil(lambda: bridge.process is None)
    assert child.returncode == -signal.SIGKILL
    assert bridge.retry.isActive() != quitting
    assert not bridge.reap.isActive()


def test_failed_helper_launch_retries_with_a_fresh_channel(bridge, qtbot, tmp_path):
    bridge.command = [str(tmp_path / "missing")]
    bridge._start()
    assert bridge.process is None and bridge.retry.isActive()
    assert not bridge.reap.isActive()
    bridge.command = [
        sys.executable,
        "-I",
        "-c",
        "import sys; input(); print('[\"applied\", 1]', flush=True); sys.stdin.read()",
    ]
    bridge.retry.start(1)
    qtbot.waitUntil(bridge.heartbeat.isActive)
    assert len(bridge.failures) == 1


def test_quit_drains_inflight_helper_reply(bridge, qtbot):
    bridge.command = [
        sys.executable,
        "-I",
        "-c",
        "import sys; input(); print('[\"applied\", 1]', flush=True); sys.stdin.read()",
    ]
    bridge._start()
    child = bridge.process
    with qtbot.waitSignal(bridge.stopped, timeout=5000):
        bridge.hide()
    assert child.returncode == 0
