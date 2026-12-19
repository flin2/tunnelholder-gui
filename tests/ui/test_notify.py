import json
import re
import sys
from dataclasses import replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_th.script import load_recording, recorded_call
from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QToolButton, QWidget

from tunnelholder_gui.model import Change, NoObservation, Snapshot, changes
from tunnelholder_gui.ui import notify
from tunnelholder_gui.ui.main import DesktopWindow
from tunnelholder_gui.ui.notify import _message

from .confirmation import confirm_disconnect

_TIMEOUT = 10000
_STATUS = ["status", "--json"]
_CHECK = ["config", "check", "--json"]
_VM = ("tunnel", "campus", "vm")
_OFFICE = ("tunnel", "campus", "office")
_LAB = ("tunnel", "lab", "vm")


class TrayStandIn(QObject):
    messageClicked = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.messages = []

    def setContextMenu(self, _menu):
        pass

    def setIcon(self, _icon):
        pass

    def setToolTip(self, _tooltip):
        pass

    def show(self):
        pass

    def hide(self):
        pass

    def showMessage(self, title, message, _icon, duration):
        self.messages.append((title, message, duration))


@pytest.fixture
def linux_desktop(monkeypatch):
    monkeypatch.setattr(notify, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        notify, "QApplication", SimpleNamespace(platformName=lambda: "xcb")
    )


@pytest.fixture
def notify_send(monkeypatch, linux_desktop):
    processes = []

    class Client(QProcess):
        killed = False

        def start(self, program, arguments):
            assert program == "notify-send"
            self.arguments = arguments
            processes.append(self)

        def readAllStandardOutput(self):
            return self.output

        def finish(self, output=b"11\ndefault\n", code=0):
            self.output = output
            self.finished.emit(code, QProcess.ExitStatus.NormalExit)

        def kill(self):
            self.killed = True

    monkeypatch.setattr(notify, "_notify_send", lambda _parent: "notify-send")
    monkeypatch.setattr(notify, "QProcess", Client)
    return processes


@pytest.fixture(params=["tray", "linux"])
def alert_action(request):
    if request.param == "tray":
        return lambda window: (window.tray.messages, window.tray.messageClicked.emit)
    clients = request.getfixturevalue("notify_send")
    return lambda _window: (clients, clients[0].finish)


@pytest.fixture
def launch(qtbot, qapp, fake_th, tmp_path, monkeypatch):
    config = tmp_path / ".config/tunnelholder/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[holder.vm]\nkind = 'lima'\n", encoding="utf-8")
    windows = []
    alerts = []
    quit_on_close = qapp.quitOnLastWindowClosed()
    organization, application = qapp.organizationName(), qapp.applicationName()
    monkeypatch.setattr(QApplication, "alert", alerts.append)

    def make(*steps, available=True):
        program, log = fake_th(recorded_call("config-path-existing"), *steps)
        window = DesktopWindow(
            program=program, tray_available=lambda: available, tray_factory=TrayStandIn
        )
        windows.append(window)
        with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
            window.show()
        return window, log, config, alerts

    try:
        yield make
    finally:
        try:
            for window in windows:
                window.poller.shutdown()
                assert window.runner.shutdown(grace=5)
                qtbot.waitUntil(
                    lambda current=window: not current._busy, timeout=_TIMEOUT
                )
                if not window._shutdown_complete:
                    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
                        window.request_quit()
        finally:
            qapp.setQuitOnLastWindowClosed(quit_on_close)
            qapp.setOrganizationName(organization)
            qapp.setApplicationName(application)


def _refresh(window, qtbot):
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as observed:
        window.refresh()
    return observed.args


def _status(scenario, *, tunnels=None, holders=None, repeat=False):
    step = recorded_call(f"status-{scenario}", repeat=repeat)
    envelope = json.loads(step["stdout"])
    data = envelope["data"]
    updated = []
    for row in data["tunnels"]:
        state = (tunnels or {}).get((row["name"], row["holder"]), row["state"])
        if state is not None:
            updated.append({**row, "state": state})
    data["tunnels"] = updated
    for row in data["holders"]:
        row["state"] = (holders or {}).get(row["name"], row["state"])
    return {**step, "stdout": json.dumps(envelope)}


def _row(window, key):
    return window.findChild(QWidget, "row:" + ":".join(key))


def _buttons(row):
    return {
        button.text(): button
        for button in row.findChildren(QPushButton)
        if button.property("rowControl") and not button.isHidden()
    }


def _calls(log):
    return [entry["argv"] for entry in log() if "argv" in entry]


@pytest.mark.parametrize(
    ("after", "key", "message", "controls"),
    [
        (
            _status("campus-down", repeat=True),
            _VM,
            "Tunnel campus on vm is down.",
            {"Connect"},
        ),
        (
            _status("campus-degraded", repeat=True),
            _VM,
            "Tunnel campus on vm is degraded.",
            {"Reconnect", "Disconnect"},
        ),
        (
            _status("campus-up", tunnels={_LAB[1:]: "degraded"}, repeat=True),
            _LAB,
            "Tunnel lab on vm is degraded.",
            {"Disconnect"},
        ),
    ],
)
def test_drop_messages_open_the_row_with_its_controls(
    launch, qtbot, after, key, message, controls
):
    window, _, _, alerts = launch(_status("campus-up"), after)
    assert window.tray.messages == []
    group = window.findChild(QWidget, "group:holder:vm")
    group.findChild(QToolButton).click()
    assert _row(window, key).isHidden()
    window.close()

    _refresh(window, qtbot)
    assert window.tray.messages == [("TunnelHolder", message, 10_000)]
    assert not window.isVisible() and not alerts
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.tray.messageClicked.emit()

    row = _row(window, key)
    assert row.isVisible() and row.property("selected")
    assert _buttons(row).keys() == controls
    assert all(button.isEnabled() for button in _buttons(row).values())
    assert window.tray.messages == [("TunnelHolder", message, 10_000)]


def test_linux_fallback_ignores_unrelated_tray_clicks(
    launch, qtbot, linux_desktop, monkeypatch
):
    monkeypatch.setattr(notify, "shutil", SimpleNamespace(which=lambda _name: None))
    window, _, _, _ = launch(_status("campus-up"), _status("campus-down"))
    window.close()
    _refresh(window, qtbot)
    assert window.tray.messages == [
        ("TunnelHolder", "Tunnel campus on vm is down.", 10_000)
    ]
    window.tray.messageClicked.emit()
    assert not window.isVisible() and window._selected is None


def test_linux_actions_select_only_their_own_row(launch, qtbot, notify_send):
    window, log, _, _ = launch(
        _status("campus-up"),
        _status("campus-down"),
        _status("campus-down", tunnels={_LAB[1:]: "degraded"}, repeat=True),
    )
    window.close()
    _refresh(window, qtbot)
    _refresh(window, qtbot)
    first, second = notify_send
    assert first.arguments == [
        "--app-name=TunnelHolder",
        "--urgency=normal",
        "--expire-time=10000",
        "--action=default=Open TunnelHolder",
        "--print-id",
        "--",
        "TunnelHolder",
        "Tunnel campus on vm is down.",
    ]
    assert second.arguments[-1] == "Tunnel lab on vm is degraded."
    window.tray.messageClicked.emit()
    assert not window.isVisible()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        first.finish()
    assert window.isVisible() and window._selected == _VM
    second.finish(b"12\ndefault\n")
    assert window._selected == _LAB and not window.tray.messages
    assert _calls(log) == [
        ["config", "path", "--json"],
        _STATUS,
        _STATUS,
        _STATUS,
        _STATUS,
    ]


@pytest.mark.parametrize(
    ("output", "code", "fallback"),
    [
        (b"11\n", 0, False),
        (b"11\n", 1, False),
        (b"11\nother\n", 0, False),
        (b"0\ndefault\n", 0, False),
        (b"0\n", 1, True),
        (b"", 1, True),
        (None, None, True),
    ],
)
def test_linux_dismissal_and_delivery_failure(
    launch, qtbot, notify_send, output, code, fallback
):
    window, _, _, _ = launch(_status("campus-up"), _status("campus-down"))
    window.close()
    _refresh(window, qtbot)
    (client,) = notify_send
    if output is None:
        client.errorOccurred.emit(QProcess.ProcessError.FailedToStart)
    else:
        client.finish(output, code)
    assert not window.isVisible()
    expected = [("TunnelHolder", "Tunnel campus on vm is down.", 10_000)]
    assert window.tray.messages == (expected if fallback else [])
    window.tray.messageClicked.emit()
    assert not window.isVisible()


def test_linux_limits_waiting_clients(launch, qtbot, notify_send, monkeypatch):
    monkeypatch.setattr(notify, "_MAX_PENDING", 1)
    window, _, _, _ = launch(
        _status("campus-up"),
        _status("campus-down"),
        _status("campus-down", tunnels={_LAB[1:]: "degraded"}),
    )
    _refresh(window, qtbot)
    _refresh(window, qtbot)
    (client,) = notify_send
    assert window.tray.messages == [
        ("TunnelHolder", "Tunnel lab on vm is degraded.", 10_000)
    ]
    timeout = client.findChild(QTimer)
    assert timeout.isActive() and timeout.isSingleShot()
    timeout.timeout.emit()
    assert client.killed


def test_linux_server_restart_and_quit_cancel_actions(launch, qtbot, notify_send):
    window, _, _, _ = launch(
        _status("campus-up"),
        _status("campus-down"),
        _status("campus-down", tunnels={_LAB[1:]: "degraded"}),
    )
    window.close()
    _refresh(window, qtbot)
    window._notifications._owner_changed(
        "org.freedesktop.Notifications", ":1.1", ":1.2"
    )
    _refresh(window, qtbot)
    first, second = notify_send
    assert first.killed and not second.killed
    first.finish()
    assert not window.isVisible()
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        window.request_quit()
    assert second.killed
    second.finish()
    assert not window.isVisible() and not window.tray.messages


def test_linux_reaps_client_before_event_loop_exits(
    launch, qtbot, monkeypatch, linux_desktop
):
    clients = []

    class WaitingClient(QProcess):
        def start(self, program, arguments):
            clients.append(self)
            super().start(program, ["-c", "import time; time.sleep(30)"])

    monkeypatch.setattr(notify, "_notify_send", lambda _parent: sys.executable)
    monkeypatch.setattr(notify, "QProcess", WaitingClient)
    window, _, _, _ = launch(_status("campus-up"), _status("campus-down"))
    _refresh(window, qtbot)
    (client,) = clients
    qtbot.waitUntil(lambda: client.state() == QProcess.ProcessState.Running)
    states = []
    window.quit_finished.connect(lambda: states.append(client.state()))
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        window.request_quit()
    assert states == [QProcess.ProcessState.NotRunning]
    assert not window.tray.messages


def test_holder_notification_selects_holders_page(launch, qtbot):
    window, _, _, _ = launch(
        _status("campus-two-holders"), _status("office-unreachable", repeat=True)
    )
    _refresh(window, qtbot)
    assert window.tray.messages == [
        ("TunnelHolder", "Holder office is unreachable.", 10_000)
    ]
    window.tray.messageClicked.emit()
    row = _row(window, ("holder", "office"))
    assert row.isVisible() and row.property("selected")
    [check] = _buttons(row).values()
    assert check.property("rowControl") == "why"
    assert check.text() == "" and "office" in check.accessibleName()


def test_one_message_names_first_three_changes(launch, qtbot):
    window, _, _, _ = launch(
        _status("campus-two-holders"),
        _status(
            "campus-two-holders",
            tunnels={_VM[1:]: "down", _OFFICE[1:]: "degraded"},
            holders={"office": "unreachable", "vm": "unreachable"},
        ),
    )
    _refresh(window, qtbot)
    assert window.tray.messages == [
        (
            "TunnelHolder",
            "Tunnel campus on vm is down.\n"
            "Tunnel campus on office is degraded.\n"
            "Holder vm is unreachable.\n"
            "And 1 more.",
            10_000,
        ),
    ]
    window.tray.messageClicked.emit()
    assert _row(window, _VM).property("selected")


def test_only_names_and_states_from_all_recording_pairs():
    recordings = Path(__file__).parents[1] / "fake_th" / "recordings"
    snapshots = []
    for path in sorted(recordings.glob("status-*.json")):
        for call in load_recording(path.stem)["calls"]:
            try:
                snapshots.append(Snapshot.from_envelope(json.loads(call["stdout"]), 0))
            except NoObservation:
                continue

    messages = {
        _message(change)
        for before, after in product(snapshots, repeat=2)
        for change in changes(before, after)
    }
    assert any(line.startswith("Holder ") for line in messages)
    assert any(line.startswith("Tunnel ") for line in messages)
    for message in messages:
        assert re.fullmatch(
            r"(?:Tunnel [a-z][a-z0-9-]* on [a-z][a-z0-9-]* is (?:down|degraded)"
            r"|Holder [a-z][a-z0-9-]* is unreachable)\.",
            message,
        )
        assert not re.search(r"alice|@|\w\.\w|\d{3,}", message)


def test_invalid_name_is_excluded_from_notification(launch, qtbot):
    def state(value):
        step = _status("campus-up")
        envelope = json.loads(step["stdout"])
        row = envelope["data"]["tunnels"][0]
        row.update(name="alice@example.edu", state=value)
        return {**step, "stdout": json.dumps(envelope)}

    window, _, _, alerts = launch(state("up"), state("down"))
    _, observed = _refresh(window, qtbot)
    assert len(observed) == 1
    assert not window.tray.messages and not alerts


def test_settings_apply_immediately_and_do_not_replay_previous_drops(launch, qtbot):
    window, _, _, _ = launch(
        _status("campus-down"),
        _status("campus-up"),
        _status("campus-down"),
        _status("campus-down"),
        _status("campus-up"),
        _status("campus-degraded"),
    )
    assert not window.tray.messages
    enabled = window.settings
    assert window.apply_settings(replace(enabled, notifications_enabled=False))
    _refresh(window, qtbot)
    _, observed = _refresh(window, qtbot)
    assert [change.key for change in observed] == [_VM]
    assert not window.tray.messages
    assert window.apply_settings(enabled)
    _refresh(window, qtbot)
    _refresh(window, qtbot)
    assert not window.tray.messages
    _refresh(window, qtbot)
    assert window.tray.messages == [
        ("TunnelHolder", "Tunnel campus on vm is degraded.", 10_000)
    ]


def test_own_down_does_not_notify(launch, qtbot):
    down = recorded_call("tunnel-vm-no-input", 2)
    window, log, _, _ = launch(_status("campus-up"), _status("campus-down"), down)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as observed:
        _buttons(_row(window, _VM))["Disconnect"].click()
        confirm_disconnect(qtbot, window)
    assert down["argv"] in _calls(log)
    assert observed.args[0].tunnels[_VM[1:]].state == "down"
    assert observed.args[1] == [] and not window.tray.messages


@pytest.mark.parametrize("returns", [False, True])
def test_pending_target_stays_cleared_after_row_disappears(
    launch, qtbot, returns, alert_action
):
    absent = _status("campus-up", tunnels={_VM[1:]: None}, repeat=not returns)
    remaining = [_status("campus-up", repeat=True)] if returns else []
    window, _, _, _ = launch(
        _status("campus-up"),
        _status("campus-down"),
        _status("campus-up"),
        absent,
        *remaining,
    )
    _refresh(window, qtbot)
    _refresh(window, qtbot)
    _, observed = _refresh(window, qtbot)
    assert not observed
    if returns:
        _refresh(window, qtbot)
    window.focus_row(_LAB)
    window.close()
    alerts, click = alert_action(window)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        click()
    assert window.isVisible() and window._selected is None
    assert len(alerts) == 1


def test_invalidation_clears_old_notification_and_later_message_selects(launch, qtbot):
    before = _status("campus-two-holders")
    drop = _status("campus-two-holders", tunnels={_OFFICE[1:]: "down"})
    lab_up = _status("campus-up")
    lab_drop = _status("campus-up", tunnels={_LAB[1:]: "degraded"}, repeat=True)
    window, _, _, _ = launch(before, drop, drop, before, lab_up, lab_drop)
    _refresh(window, qtbot)
    assert window.tray.messages[0][1] == "Tunnel campus on office is down."
    old = window.latest_snapshot
    window.actions.config_changed()
    window.poller.polled.emit(old, [Change("tunnel", _OFFICE, "up", "down")])
    assert len(window.tray.messages) == 1
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as observed:
        pass
    assert window.poller.generation == 1
    assert observed.args[1] == []
    assert window.latest_snapshot.tunnels[_OFFICE[1:]].state == "down"
    window.tray.messageClicked.emit()
    assert window._selected is None

    _refresh(window, qtbot)
    _refresh(window, qtbot)
    _refresh(window, qtbot)
    assert [message[1] for message in window.tray.messages] == [
        "Tunnel campus on office is down.",
        "Tunnel lab on vm is degraded.",
    ]
    window.tray.messageClicked.emit()
    assert _row(window, _LAB).property("selected")


@pytest.mark.parametrize("click_before_watcher", [False, True])
def test_click_after_save_clears_previous_target(
    launch, qtbot, click_before_watcher, alert_action
):
    window, log, config, _ = launch(
        _status("campus-up"),
        _status("campus-down"),
        _status("campus-down", tunnels={_LAB[1:]: "down"}, repeat=True),
        recorded_call("config-check-passing"),
    )
    _refresh(window, qtbot)
    alerts, click = alert_action(window)
    assert len(alerts) == 1
    window.focus_row(_VM)
    window.close()

    invalidations = []
    window.actions.targets_changed.connect(invalidations.append)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as observed:
        config.write_text("# configuration saved", encoding="utf-8")
        if click_before_watcher:
            click()
            assert window.isVisible() and window._selected is None

    assert invalidations == [False, True]
    assert observed.args[0].generation == 1 and not observed.args[1]
    assert observed.args[0].tunnels[_LAB[1:]].state == "down"
    if not click_before_watcher:
        with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
            click()
    assert window.isVisible() and window._selected is None
    qtbot.waitUntil(lambda: _CHECK in _calls(log), timeout=_TIMEOUT)
    assert len(alerts) == 1


def test_validation_only_check_preserves_notification_baseline(
    launch, qtbot, monkeypatch
):
    desktop_calls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", desktop_calls.append)
    window, log, _, alerts = launch(
        _status("campus-up"),
        recorded_call("status-campus-down", delay=1.0),
        recorded_call("config-check-passing"),
    )
    invalidations = []
    window.actions.targets_changed.connect(invalidations.append)
    old_control = _buttons(_row(window, _VM))["Disconnect"]
    link = window.findChild(QPushButton, "configFilename")
    link.click()
    check = next(
        button
        for button in window.findChildren(QPushButton)
        if button.isVisible() and button.text() == "Check configuration"
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as observed:
        window.refresh()
        qtbot.waitUntil(lambda: _calls(log).count(_STATUS) == 2, timeout=_TIMEOUT)
        check.click()
        assert old_control.isEnabled() and window.poller.generation == 0
        qtbot.waitUntil(
            lambda: any(
                label.isVisible() and label.text() == "Configuration is valid."
                for label in window.findChildren(QLabel)
            ),
            timeout=_TIMEOUT,
        )
        assert old_control.isEnabled()
    assert observed.args[1] == [Change("tunnel", _VM, "up", "down")]
    assert _calls(log) == [["config", "path", "--json"], _STATUS, _STATUS, _CHECK]
    assert not desktop_calls and not alerts
    assert invalidations == [] and window.poller.generation == 0
    assert window.tray.messages == [
        ("TunnelHolder", "Tunnel campus on vm is down.", 10_000)
    ]


def test_window_only_alerts_and_reveals_the_row(launch, qtbot, monkeypatch):
    def crowded_snapshot(state):
        step = _status("campus-up", tunnels={_LAB[1:]: state})
        envelope = json.loads(step["stdout"])
        campus, lab = envelope["data"]["tunnels"]
        envelope["data"]["tunnels"] = [
            {**campus, "name": name, "state": "down"}
            for name in ("alice", "office", "cluster", "vm", "campus")
        ] + [lab]
        return {**step, "stdout": json.dumps(envelope)}

    window, _, _, alerts = launch(
        crowded_snapshot("up"), crowded_snapshot("down"), available=False
    )
    window.resize(window.minimumSize())
    scroll = window._pages["tunnel"].scroll
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() > 0, timeout=_TIMEOUT)
    group = window.findChild(QWidget, "group:holder:vm")
    group.findChild(QToolButton).click()
    assert _row(window, _LAB).isHidden() and not alerts
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() == 0, timeout=_TIMEOUT)

    def unexpected_focus(_key):
        pytest.fail("An attention request activated the window.")

    monkeypatch.setattr(window, "focus_row", unexpected_focus)
    _refresh(window, qtbot)
    row = _row(window, _LAB)
    assert alerts == [window]
    assert row.isVisible() and row.property("selected")
    viewport = window._pages["tunnel"].scroll.viewport()
    # Wait for the expanded layout before testing the row position.
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() > 0, timeout=_TIMEOUT)
    QApplication.processEvents()
    qtbot.waitUntil(
        lambda: viewport.rect().contains(row.mapTo(viewport, row.rect().center())),
        timeout=_TIMEOUT,
    )


def test_quitting_ignores_queued_notification_and_click(launch, qtbot):
    window, _, _, _ = launch(_status("campus-up"), _status("campus-down", repeat=True))
    _refresh(window, qtbot)
    window.close()
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        window.request_quit()
        window.poller.polled.emit(
            window.latest_snapshot, [Change("tunnel", _VM, "up", "down")]
        )
        window.tray.messageClicked.emit()
        assert not window.isVisible()
    assert len(window.tray.messages) == 1
