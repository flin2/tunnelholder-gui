import json
import sys
from dataclasses import replace
from unittest.mock import Mock

import pytest
from fake_th.script import recorded_call
from PySide6.QtCore import QObject, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialogButtonBox,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
    QWidget,
)

from tunnelholder_gui import commands
from tunnelholder_gui.model import Overall
from tunnelholder_gui.runner import Result
from tunnelholder_gui.ui.mac_menu import MenuActions
from tunnelholder_gui.ui.main import DesktopWindow
from tunnelholder_gui.ui.tray import _mark, make_icon, tooltip

from .confirmation import confirm_disconnect, connection_prompt, hold_poll_result

_TIMEOUT = 10000
_STATUS = ["status", "--json"]
_CHECK = ["config", "check", "--json"]
_VM = ("tunnel", "campus", "vm")
_OFFICE = ("tunnel", "campus", "office")
_NO_TRAY = (
    "No system tray found: running as a window only, without desktop notifications."
)
_COMMANDS = ["Open TunnelHolder", "Refresh", "Diagnose", "Quit"]


class TrayStandIn(QObject):
    messageClicked = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.visible = False

    def setContextMenu(self, menu):
        self.menu = menu

    def setIcon(self, icon):
        self.icon = icon

    def setToolTip(self, tooltip):
        self.tooltip = tooltip

    def showMessage(self, _title, _message, _icon, _duration):
        pass

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


@pytest.fixture
def launch(qtbot, qapp, fake_th, tmp_path):
    config = tmp_path / ".config/tunnelholder/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[holder.vm]\nkind = 'lima'\n", encoding="utf-8")
    opened = []
    quit_on_close = qapp.quitOnLastWindowClosed()
    organization, application = qapp.organizationName(), qapp.applicationName()

    def make(*steps, available=True, path=None):
        program, log = fake_th(path or recorded_call("config-path-existing"), *steps)
        created = []

        def create(parent):
            tray = TrayStandIn(parent)
            created.append(tray)
            return tray

        window = DesktopWindow(
            program=program, tray_available=lambda: available, tray_factory=create
        )
        opened.append(window)
        assert len(created) == int(available)
        window.show()
        return window, log, config

    try:
        yield make
    finally:
        try:
            for window in opened:
                window.poller.shutdown()
                assert window.runner.shutdown(grace=5)
                qtbot.waitUntil(
                    lambda current=window: not current._busy, timeout=_TIMEOUT
                )
                if window._quit_prompt is not None:
                    window._quit_prompt.reject()
                if not window._shutdown_complete:
                    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
                        window.request_quit()
        finally:
            qapp.setQuitOnLastWindowClosed(quit_on_close)
            qapp.setOrganizationName(organization)
            qapp.setApplicationName(application)


def _calls(log):
    return [entry["argv"] for entry in log() if "argv" in entry]


def _actions(tray):
    return [action for action in tray.menu.actions() if not action.isSeparator()]


def _entries(tray):
    return [action for action in _actions(tray) if action.data() is not None]


def _entry(tray, key, operation):
    return next(
        action for action in _entries(tray) if action.data() == (key, operation)
    )


def _command(tray, label):
    return next(action for action in _actions(tray) if action.text() == label)


def _window_control(window, key, operation):
    row = window.findChild(QWidget, "row:" + ":".join(key))
    return next(
        control
        for control in row.findChildren(QPushButton)
        if control.property("rowControl") == operation and not control.isHidden()
    )


def _texts(window):
    return [label.text() for label in window.findChildren(QLabel) if label.isVisible()]


def _status_with_openvpn():
    step = recorded_call("status-campus-up")
    envelope = json.loads(step["stdout"])
    envelope["data"]["tunnels"][0]["kind"] = "openvpn"
    return {**step, "stdout": json.dumps(envelope)}


@pytest.mark.parametrize(
    ("scenario", "index", "state", "lines"),
    [
        (
            "status-campus-up",
            0,
            "all-up",
            [
                "vm — Running",
                "Stop vm",
                "campus — Up",
                "lab — Up",
            ],
        ),
        (
            "status-campus-down",
            0,
            "not-all-up",
            [
                "vm — Running",
                "Stop vm",
                "campus — Down",
                "lab — Up",
            ],
        ),
        (
            "status-campus-degraded",
            0,
            "degraded",
            [
                "vm — Running",
                "Stop vm",
                "campus — Degraded",
                "lab — Up",
            ],
        ),
        (
            "status-campus-two-holders",
            0,
            "all-up",
            [
                "vm — Running",
                "Stop vm",
                "campus — Up",
                "office — Running",
                "campus — Up",
            ],
        ),
        (
            "status-office-unreachable",
            0,
            "holder-unreachable",
            [
                "vm — Stopped",
                "Start vm",
                "office — Unreachable",
                "No tunnels configured",
            ],
        ),
        (
            "status-vm-stopped",
            0,
            "not-all-up",
            [
                "vm — Stopped",
                "Start vm",
                "campus — Unknown · status unavailable",
            ],
        ),
        (
            "status-vm-missing",
            0,
            "not-all-up",
            ["vm — Missing", "campus — Unknown · status unavailable"],
        ),
        (
            "status-vm-unreachable",
            0,
            "holder-unreachable",
            ["vm — Unreachable", "campus — Unknown · status unavailable"],
        ),
        (
            "status-tailscale-ssh",
            0,
            "all-up",
            [
                "lab — Running",
                "lab — Up · managed on the holder",
            ],
        ),
        (
            "status-unavailable",
            0,
            "holder-unreachable",
            [
                "office — Unreachable",
                "No tunnels configured",
            ],
        ),
        (
            "status-routes",
            0,
            "no-tunnels",
            [
                "vm — Stopped",
                "Start vm",
                "No tunnels configured",
            ],
        ),
        ("status-keys", 0, "no-tunnels", ["No tunnels configured"]),
        ("status-keys", 1, "no-tunnels", ["No tunnels configured"]),
        (
            "openvpn",
            0,
            "all-up",
            [
                "vm — Running",
                "Stop vm",
                "campus — Up · not supported by this version",
                "lab — Up",
            ],
        ),
    ],
)
def test_status_recordings_render_expected_menu(
    launch, qtbot, scenario, index, state, lines
):
    step = (
        _status_with_openvpn()
        if scenario == "openvpn"
        else recorded_call(scenario, index)
    )
    window, _, _ = launch(step)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    tray = window.tray
    assert isinstance(tray.menu, QMenu)
    assert [action.text() for action in _actions(tray)] == lines + _COMMANDS
    assert tray.tooltip == tooltip(Overall(state, False))
    assert (
        tray.icon.pixmap(22).toImage()
        == make_icon(Overall(state, False)).pixmap(22).toImage()
    )
    for action in _actions(tray):
        marked = " — " in action.text() or action.text().startswith(("Start ", "Stop "))
        assert action.icon().isNull() != marked
        entry = action.data()
        if entry is not None:
            key, operation = entry
            assert action.isEnabled()
            assert action.isCheckable() == (key[0] == "tunnel")
            assert action.isChecked() == (operation == "down")
        elif action.text() not in _COMMANDS:
            assert not action.isEnabled() and not action.isCheckable()


@pytest.mark.parametrize("mask", [False, True])
def test_state_shapes_and_busy_badges_at_each_size(qapp, mask):
    normal = ["holder-unreachable", "not-all-up", "all-up", "no-tunnels"]
    states = normal + ["degraded", "mismatch"]
    for size in (16, 22, 44, 64):
        silhouettes = set()
        logo = make_icon(Overall("all-up", False), mask=mask).pixmap(size).toImage()
        for state in states:
            status = Overall(state, False)
            icon = make_icon(status, mask=mask)
            assert icon.isMask() == mask
            assert QSize(size, size) in icon.availableSizes()
            idle = icon.pixmap(size).toImage()
            busy = make_icon(Overall(state, True), mask=mask).pixmap(size).toImage()
            assert idle.pixelColor(0, 0).alpha() == 0
            assert busy != idle
            assert (idle == logo) == (state in normal)
            if mask:
                assert all(
                    busy.pixelColor(x, y).red() == 0
                    for x in range(size)
                    for y in range(size)
                    if busy.pixelColor(x, y).alpha() > 0
                )
            silhouettes.add(
                bytes(
                    idle.pixelColor(x, y).alpha()
                    for x in range(size)
                    for y in range(size)
                )
            )
        assert len(silhouettes) == 3  # Th, degraded, version mismatch


@pytest.mark.parametrize("hidden", [False, True])
def test_tray_dispatch_matches_window_and_keeps_failed_offer(launch, qtbot, hidden):
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    status = recorded_call("tunnel-office-sudo-no-input", repeat=True)
    window, log, _ = launch(status, {**failure, "repeat": True})
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    row = window.findChild(QWidget, "row:" + ":".join(_OFFICE))

    header = window.findChild(QWidget, "group:holder:office")
    header.findChild(QToolButton).click()
    assert row.isHidden()
    if hidden:
        window.close()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as tray:
            _entry(window.tray, _OFFICE, "up").trigger()
    if hidden:
        assert window.isHidden()
        _command(window.tray, "Open TunnelHolder").trigger()

    def check_offer():
        assert row.isVisible() and row.property("selected")
        assert "Action failed" in _texts(row)
        assert any(
            control.text() == "Run in terminal"
            and control.isVisible()
            and control.isEnabled()
            for control in row.findChildren(QPushButton)
        )

    check_offer()

    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as button:
        _window_control(window, _OFFICE, "up").click()
    assert tray.args[0:2] == button.args[0:2] == [_OFFICE, "up"]
    assert tray.args[2].invocation == button.args[2].invocation
    assert tray.args[3] == button.args[3]
    assert _calls(log).count(failure["argv"]) == 2
    check_offer()


def test_hidden_tray_disconnect_clears_other_row_failure_only_after_confirmation(
    launch, qtbot
):
    status = recorded_call("status-campus-two-holders", repeat=True)
    envelope = json.loads(status["stdout"])
    office = next(t for t in envelope["data"]["tunnels"] if t["holder"] == "office")
    office.update(state="down", since=None)
    status["stdout"] = json.dumps(envelope)
    failed = recorded_call("tunnel-office-sudo-no-input", 1)
    down = recorded_call("tunnel-vm-no-input", 2)
    window, log, _ = launch(status, failed, down)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
            _entry(window.tray, _OFFICE, "up").trigger()
    row = window.findChild(QWidget, "row:" + ":".join(_OFFICE))
    retry = next(
        control
        for control in row.findChildren(QPushButton)
        if control.text() == "Run in terminal" and control.isEnabled()
    )
    assert "Action failed" in _texts(row)
    window.close()
    assert window.isHidden()

    _entry(window.tray, _VM, "down").trigger()
    prompt = connection_prompt(qtbot, window)
    assert window.isHidden()
    assert prompt.text() == 'Disconnect "campus" on "vm"?'
    qtbot.keyClick(prompt, Qt.Key.Key_Escape)
    assert retry.isEnabled()
    assert down["argv"] not in _calls(log)
    assert not window.actions.busy(_VM)

    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _entry(window.tray, _VM, "down").trigger()
        confirm_disconnect(qtbot, window)
    assert finished.args[:2] == [_VM, "down"]
    assert _calls(log).count(down["argv"]) == 1 and window.isHidden()
    assert not any(
        control.text() == "Run in terminal" and control.isEnabled()
        for control in row.findChildren(QPushButton)
    )
    assert failed["stderr"][0] in window.log.view.toPlainText()


@pytest.mark.parametrize("minimized", [False, True])
def test_tray_reuses_disconnect_without_showing_window(launch, qtbot, minimized):
    status = recorded_call("status-campus-two-holders", repeat=True)
    window, log, _ = launch(status)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    if minimized:
        window.showMinimized()
    else:
        window.close()
    _entry(window.tray, _OFFICE, "down").trigger()
    prompt = connection_prompt(qtbot, window)
    _entry(window.tray, _VM, "down").trigger()
    assert connection_prompt(qtbot, window) is prompt
    assert window.isMinimized() if minimized else window.isHidden()
    assert window._selected == _OFFICE
    prompt.reject()
    assert _calls(log)[1:] == [status["argv"]]
    _command(window.tray, "Open TunnelHolder").trigger()
    office = window.findChild(QWidget, "row:" + ":".join(_OFFICE))
    assert office.isVisible() and office.property("selected")


def test_quit_dismisses_hidden_tray_disconnect(launch, qtbot):
    status = recorded_call("status-campus-up")
    window, log, _ = launch(status)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.close()
    _entry(window.tray, _VM, "down").trigger()
    prompt = connection_prompt(qtbot, window)

    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        with qtbot.waitSignal(prompt.finished, timeout=_TIMEOUT):
            _command(window.tray, "Quit").trigger()
    assert not window.tray.visible and window.isHidden()
    assert _calls(log) == [["config", "path", "--json"], status["argv"]]


def test_open_menu_stale_action_cannot_invert_or_move_to_another_holder(launch, qtbot):
    window, log, _ = launch(
        recorded_call("status-campus-two-holders"), recorded_call("status-campus-down")
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    menu = window.tray.menu
    first = _entry(window.tray, _OFFICE, "down")
    same_key = _entry(window.tray, _VM, "down")
    seen = []

    def at_refresh(_snapshot, _changes):
        seen.extend([first.isEnabled(), same_key.isEnabled()])
        first.trigger()
        same_key.trigger()
        # Even a signal delivered for an obsolete action cannot dispatch.
        first.triggered.emit()
        same_key.triggered.emit()

    window.poller.polled.connect(at_refresh)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _command(window.tray, "Refresh").trigger()
    assert seen == [False, False]
    assert _entry(window.tray, _VM, "up").isEnabled()
    assert menu is window.tray.menu
    assert _calls(log) == [["config", "path", "--json"], _STATUS, _STATUS]


@pytest.mark.parametrize("key", [_VM, _OFFICE])
def test_refresh_during_click_cannot_trigger_replacement(launch, qtbot, key):
    if key == _VM:
        first = recorded_call("status-campus-up")
        second = recorded_call("status-campus-down", repeat=True)
        operation = "up"
        command = recorded_call("tunnel-vm-no-input")
    else:
        first = recorded_call("status-campus-two-holders")
        envelope = json.loads(first["stdout"])
        envelope["data"]["holders"].reverse()
        envelope["data"]["tunnels"].reverse()
        second = {**first, "stdout": json.dumps(envelope), "repeat": True}
        operation = "down"
        command = recorded_call("tunnel-vm-no-input", 2)
    window, log, _ = launch(first, second, command)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    menu = window.tray.menu
    menu.popup(QPoint(120, 120))
    QTest.qWait(50)
    pos = menu.actionGeometry(_entry(window.tray, key, "down")).center()
    QTest.mouseMove(menu, pos)
    QTest.mousePress(menu, Qt.MouseButton.LeftButton, pos=pos)
    QTest.qWait(8)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    QTest.qWait(25)
    pos += QPoint(2, 0)
    QTest.mouseMove(menu, pos)
    QTest.mouseRelease(menu, Qt.MouseButton.LeftButton, pos=pos)
    assert not window._busy
    assert not menu.isVisible()

    menu.popup(QPoint(120, 120))
    menu.setActiveAction(_entry(window.tray, _VM, operation))
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        QTest.keyClick(menu, Qt.Key.Key_Return)
        if operation == "down":
            confirm_disconnect(qtbot, window)
    assert _calls(log).count(command["argv"]) == 1


def test_save_blocks_live_click_and_inflight_status(launch, qtbot):
    end = recorded_call("tunnel-vm-no-input", 2)
    window, log, config = launch(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-up", delay=0.7),
        recorded_call("status-campus-up", repeat=True),
        recorded_call("config-check-passing"),
        end,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.refresh()
    qtbot.waitUntil(lambda: _calls(log).count(_STATUS) == 2, timeout=_TIMEOUT)
    original = _entry(window.tray, _VM, "down")
    snapshots = []

    def observe(snapshot, _changes):
        snapshots.append(snapshot.generation)
        if snapshot.generation == 0:
            assert all(not action.isEnabled() for action in _entries(window.tray))
            _entry(window.tray, _VM, "down").trigger()

    window.poller.polled.connect(observe)
    config.write_text("# saved before the queued watcher signal", encoding="utf-8")
    with qtbot.waitSignal(window.actions.targets_changed, timeout=_TIMEOUT) as invalid:
        original.trigger()
    assert invalid.args == [False]
    assert "Configuration changed: refreshing" in [
        action.text() for action in _actions(window.tray)
    ]
    assert all(not action.isEnabled() for action in _entries(window.tray))
    qtbot.waitUntil(lambda: snapshots == [0, 1], timeout=_TIMEOUT)
    assert _CHECK in _calls(log)
    assert end["argv"] not in _calls(log)
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _entry(window.tray, _VM, "down").trigger()
        confirm_disconnect(qtbot, window)
    assert end["argv"] in _calls(log)


def test_success_waits_for_status_started_after_own_action(launch, qtbot):
    down = recorded_call("tunnel-vm-no-input", 2)
    window, log, _ = launch(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", repeat=True),
        down,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _command(window.tray, "Refresh").trigger()
    with hold_poll_result(qtbot, window.poller):
        assert _calls(log).count(_STATUS) == 2
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
            _entry(window.tray, _VM, "down").trigger()
            confirm_disconnect(qtbot, window)
        assert not _entry(window.tray, _VM, "down").isEnabled()
        assert "Action in progress" not in window.tray.tooltip

    assert window.latest_snapshot.tunnels[("campus", "vm")].state == "up"
    stale = _entry(window.tray, _VM, "down")
    assert not stale.isEnabled()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as fresh:
        stale.trigger()
        assert not any(
            box.isVisible()
            for box in window.findChildren(QMessageBox, "disconnectPrompt")
        )
    assert fresh.args[0].tunnels[("campus", "vm")].state == "down"
    assert _entry(window.tray, _VM, "up").isEnabled()
    assert _calls(log)[1:] == [_STATUS, _STATUS, down["argv"], _STATUS]


def test_first_launch_missing_config_points_to_window(launch, qtbot):
    window, _, _ = launch(path=recorded_call("config-path-missing"))
    qtbot.waitUntil(lambda: window.config_path is not None, timeout=_TIMEOUT)
    assert [item.text() for item in _actions(window.tray)] == [
        "Open TunnelHolder to create a configuration",
        *_COMMANDS,
    ]


@pytest.mark.parametrize(
    ("key", "operation", "recording"),
    [(_VM, "up", "tunnel-vm-no-input"), (("holder", "vm"), "stop", "holder-stop")],
)
def test_move_config_keeps_only_cancel_until_restored(
    launch, qtbot, key, operation, recording
):
    action = recorded_call(recording, wait_signal=True)
    window, log, config = launch(
        recorded_call("status-campus-down"),
        action,
        recorded_call("status-missing-config"),
        recorded_call("config-check-failing"),
        recorded_call("config-path-missing"),
        recorded_call("config-path-existing"),
        recorded_call("status-campus-up", repeat=True),
        recorded_call("config-check-passing", repeat=True),
        recorded_call("tunnel-vm-no-input", 2),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    tray = window.tray
    _entry(tray, key, operation).trigger()
    qtbot.waitUntil(lambda: action["argv"] in _calls(log), timeout=_TIMEOUT)
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        moved = config.rename(config.with_suffix(".saved"))
    _command(tray, "Refresh").trigger()
    qtbot.waitUntil(lambda: _command(tray, "Refresh").isEnabled(), timeout=_TIMEOUT)
    assert [item.data() for item in _entries(tray)] == [(key, "cancel")]
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _entry(tray, key, "cancel").trigger()
    assert finished.args[2].failure == "cancelled"
    assert [item.text() for item in _actions(tray)] == [
        "Open TunnelHolder to create a configuration",
        *_COMMANDS,
    ]
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        moved.rename(config)
        _command(tray, "Refresh").trigger()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as restored:
        _entry(tray, _VM, "down").trigger()
        confirm_disconnect(qtbot, window)
    assert restored.args[:2] == [_VM, "down"]


def test_invalid_config_keeps_cancellation_and_busy_icon(launch, qtbot):
    down = recorded_call("tunnel-vm-no-input", 2, wait_signal=True)
    window, log, config = launch(
        recorded_call("status-campus-up"),
        recorded_call("status-missing-config", repeat=True),
        recorded_call("config-check-failing"),
        down,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    idle = window.tray.icon.pixmap(22).toImage()
    _entry(window.tray, _VM, "down").trigger()
    confirm_disconnect(qtbot, window)
    qtbot.waitUntil(lambda: down["argv"] in _calls(log), timeout=_TIMEOUT)
    assert _entry(window.tray, _VM, "cancel").isEnabled()
    assert "Action in progress" in window.tray.tooltip
    assert window.tray.icon.pixmap(22).toImage() != idle

    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        config.write_text("invalid configuration = [", encoding="utf-8")
    assert not window.actions.targets_valid()
    enabled = [action.data() for action in _entries(window.tray) if action.isEnabled()]
    assert enabled == [(_VM, "cancel")]
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _entry(window.tray, _VM, "cancel").trigger()
    assert finished.args[2].failure == "cancelled"
    assert not any(action.isEnabled() for action in _entries(window.tray))
    assert "Action in progress" not in window.tray.tooltip


@pytest.mark.parametrize("failure", ["configuration", "unsupported"])
def test_failed_status_blocks_previous_targets(launch, qtbot, failure):
    failed = recorded_call("status-missing-config")
    if failure == "unsupported":
        envelope = json.loads(failed["stdout"])
        envelope["tunnelholder"] = "99.0.0"
        failed["stdout"] = json.dumps(envelope)
    window, log, _ = launch(recorded_call("status-campus-up"), failed)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        _command(window.tray, "Refresh").trigger()
    assert _entries(window.tray)
    assert all(not action.isEnabled() for action in _entries(window.tray))
    _entry(window.tray, _VM, "down").trigger()
    assert _calls(log) == [["config", "path", "--json"], _STATUS, _STATUS]


def test_timeout_marks_retained_tray_status_stale_until_recovery(launch, qtbot):
    window, _, _ = launch(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-up", wait_signal=True),
        recorded_call("status-campus-up"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    tray = window.tray
    fresh = tray.icon.pixmap(22).toImage()
    window.runner._runner._read_timeout = 1.5
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT) as failed:
        _command(tray, "Refresh").trigger()
    assert failed.args[0].failure == "timeout"
    assert tray.icon.pixmap(22).toImage() != fresh
    assert "Status unavailable" in tray.tooltip and "All tunnels up" not in tray.tooltip
    assert "Status unavailable" in _actions(tray)[0].text()
    retained = _entry(tray, _VM, "down")
    assert "last known" in retained.text() and not retained.isCheckable()
    assert not retained.isEnabled()
    assert not _window_control(window, _VM, "down").isEnabled()
    assert _window_control(window, _VM, "reconnect").isEnabled()
    window.hide()
    retained.trigger()
    assert not window.findChildren(QMessageBox, "disconnectPrompt")
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _command(tray, "Refresh").trigger()
    assert tray.icon.pixmap(22).toImage() == fresh
    assert "All tunnels up" in tray.tooltip
    assert _entry(tray, _VM, "down").text() == "campus — Up"
    assert _entry(tray, _VM, "down").isEnabled()
    assert _window_control(window, _VM, "down").isEnabled()


@pytest.mark.parametrize("conflict", ["holder", "daemon"])
def test_disconnect_disabled_only_for_conflicting_actions(launch, qtbot, conflict):
    if conflict == "holder":
        status = recorded_call("status-campus-two-holders", repeat=True)
        busy, blocked, unaffected = ("holder", "vm"), _VM, _OFFICE
        action = recorded_call("holder-stop", wait_signal=True)
    else:
        status = recorded_call("status-campus-up", repeat=True)
        envelope = json.loads(status["stdout"])
        vpn, lab = envelope["data"]["tunnels"]
        vpn["name"] = "cluster"
        envelope["data"]["tunnels"].append(dict(lab, name="campus"))
        status["stdout"] = json.dumps(envelope)
        busy, blocked, unaffected = (
            _VM,
            ("tunnel", "lab", "vm"),
            ("tunnel", "cluster", "vm"),
        )
        action = recorded_call("tunnel-vm-no-input", 2, wait_signal=True)
    window, log, _ = launch(status, action)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    tray = window.tray
    if conflict == "holder":
        _entry(tray, busy, "stop").trigger()
    else:
        _entry(tray, busy, "down").trigger()
        confirm_disconnect(qtbot, window)
    qtbot.waitUntil(lambda: action["argv"] in _calls(log), timeout=_TIMEOUT)
    assert not _window_control(window, blocked, "down").isEnabled()
    assert not _entry(tray, blocked, "down").isEnabled()
    assert _entry(tray, blocked, "down").isChecked()
    assert _window_control(window, unaffected, "down").isEnabled()
    assert _entry(tray, unaffected, "down").isEnabled()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _entry(tray, busy, "cancel").trigger()
    assert _window_control(window, blocked, "down").isEnabled()
    assert _entry(tray, blocked, "down").isEnabled()


def test_route_action_also_marks_icon_busy(launch, qtbot):
    action = recorded_call("master-up-no-input", 1, wait_signal=True)
    window, log, _ = launch(recorded_call("master-up-no-input", repeat=True), action)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    route = ("route", "cluster")
    _window_control(window, route, "open").click()
    qtbot.waitUntil(lambda: action["argv"] in _calls(log), timeout=_TIMEOUT)
    assert "Action in progress" in window.tray.tooltip
    assert all("cluster" not in entry.text() for entry in _actions(window.tray))
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        window.actions.cancel(route)
    assert "Action in progress" not in window.tray.tooltip


@pytest.mark.parametrize(
    "plugin,available,accepted",
    [
        ("cocoa", True, True),
        ("cocoa", True, False),
        ("cocoa", False, False),
        ("xcb", True, False),
    ],
)
def test_accessory_policy_only_for_mac_tray(
    launch, qtbot, monkeypatch, plugin, available, accepted
):
    monkeypatch.setattr(QApplication, "platformName", lambda: plugin)
    appkit = Mock(NSApplicationActivationPolicyAccessory=1)
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    native = appkit.NSApplication.sharedApplication.return_value
    # A false setter result can also mean the requested policy was already set.
    native.setActivationPolicy_.return_value = False
    native.activationPolicy.return_value = int(accepted)

    window, _, _ = launch(recorded_call("status-campus-up"), available=available)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    if available and plugin == "cocoa":
        native.setActivationPolicy_.assert_called_once_with(1)
        native.activationPolicy.assert_called_once_with()
    else:
        appkit.NSApplication.sharedApplication.assert_not_called()
    warning = "Dock icon" in window.log.view.toPlainText()
    assert warning == (available and plugin == "cocoa" and not accepted)


def test_no_tray_has_persistent_compact_footer_and_closes(launch, qtbot, qapp):
    window, _, _ = launch(recorded_call("status-campus-up"), available=False)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    assert window.tray is None and qapp.quitOnLastWindowClosed()
    assert _NO_TRAY in _texts(window)
    window.resize(660, 435)
    qtbot.waitUntil(lambda: window.size() == QSize(660, 435), timeout=_TIMEOUT)
    window.toggle_log()
    assert window.size() == QSize(660, 435)
    note = next(
        label for label in window.findChildren(QLabel) if label.text() == _NO_TRAY
    )
    assert note.isVisible() and note.height() >= note.heightForWidth(note.width())
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        window.close()
    assert not window.isVisible()


def test_present_tray_hides_restores_diagnoses_and_confirms_quit(launch, qtbot, qapp):
    down = recorded_call("tunnel-vm-no-input", 2, wait_signal=True)
    window, log, _ = launch(recorded_call("status-campus-up", repeat=True), down)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    tray = window.tray
    assert tray.visible and not qapp.quitOnLastWindowClosed()
    assert _NO_TRAY not in _texts(window)

    window.close()
    assert not window.isVisible() and tray.visible
    _command(tray, "Open TunnelHolder").trigger()
    assert window.isVisible()
    window.showMinimized()
    _command(tray, "Open TunnelHolder").trigger()
    assert window.isVisible() and not window.isMinimized()

    window.close()
    _command(tray, "Diagnose").trigger()
    dialog = window.findChild(QWidget, "diagnoseDialog")
    assert window.isVisible() and dialog is not None and dialog.isVisible()
    dialog.close()
    _entry(tray, _VM, "down").trigger()
    confirm_disconnect(qtbot, window)
    qtbot.waitUntil(lambda: down["argv"] in _calls(log), timeout=_TIMEOUT)
    window.close()
    _command(tray, "Quit").trigger()
    prompt = window.findChild(QMessageBox)
    assert window.isVisible() and prompt is not None and prompt.isVisible()
    assert window.actions.busy(_VM) and tray.visible
    next(
        button for button in prompt.buttons() if button.text() == "Keep running"
    ).click()
    assert tray.visible and window.actions.busy(_VM)

    _command(tray, "Quit").trigger()
    prompt = window._quit_prompt
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        next(
            button
            for button in prompt.buttons()
            if button.text() == "Cancel it and quit"
        ).click()
    assert not window.isVisible() and not tray.visible
    assert any("signal" in entry for entry in log())


def test_refresh_retires_entry_even_if_same_command_is_still_available(launch, qtbot):
    down = recorded_call("tunnel-office-down-no-input")
    window, log, _ = launch(
        recorded_call("status-campus-two-holders", repeat=True), down
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    prior = _entry(window.tray, _OFFICE, "down")

    def try_retired(_snapshot, _changes):
        assert not prior.isEnabled()
        prior.setEnabled(True)
        prior.trigger()

    window.poller.polled.connect(try_retired)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _command(window.tray, "Refresh").trigger()
    window.poller.polled.disconnect(try_retired)
    assert not window.actions.busy(_OFFICE)
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _entry(window.tray, _OFFICE, "down").trigger()
        confirm_disconnect(qtbot, window)
    assert _calls(log).count(down["argv"]) == 1


@pytest.mark.parametrize(
    ("scenario", "operation"),
    [("status-vm-stopped", "start"), ("status-campus-up", "stop")],
)
def test_lima_commands_use_shared_actions(launch, qtbot, scenario, operation):
    step = recorded_call(f"holder-{operation}")
    window, log, _ = launch(recorded_call(scenario, repeat=True), step)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    key = ("holder", "vm")
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _entry(window.tray, key, operation).trigger()
    assert finished.args[:2] == [key, operation]
    assert _calls(log).count(step["argv"]) == 1


def test_disappearing_tunnel_keeps_cancel(launch, qtbot):
    down = recorded_call("tunnel-office-down-no-input", wait_signal=True)
    window, log, _ = launch(
        recorded_call("status-campus-two-holders"),
        recorded_call("status-campus-up", repeat=True),
        down,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _entry(window.tray, _OFFICE, "down").trigger()
    confirm_disconnect(qtbot, window)
    qtbot.waitUntil(lambda: down["argv"] in _calls(log), timeout=_TIMEOUT)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _command(window.tray, "Refresh").trigger()
    unavailable = _command(window.tray, "campus — Unavailable · Action in progress")
    image = unavailable.icon().pixmap(32).toImage()
    reference = QAction()
    _mark(reference, "unknown", window.tray.menu)
    assert image == reference.icon().pixmap(32).toImage()
    _mark(reference, "down", window.tray.menu)
    assert image != reference.icon().pixmap(32).toImage()
    assert _entry(window.tray, _VM, "down").isEnabled()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _entry(window.tray, _OFFICE, "cancel").trigger()
    assert not any(action.data()[0] == _OFFICE for action in _entries(window.tray))


def test_tray_stays_visible_until_shutdown_finishes(launch, qtbot, monkeypatch):
    window, _, _ = launch(recorded_call("status-campus-up"))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    completed = False
    attempts = []
    shutdown = window.runner.shutdown

    def attempt(grace):
        attempts.append(grace)
        return completed and shutdown(grace=grace)

    with monkeypatch.context() as patch:
        patch.setattr(window.runner, "shutdown", attempt)
        _command(window.tray, "Quit").trigger()
        qtbot.waitUntil(lambda: bool(attempts), timeout=_TIMEOUT)
        assert window.tray.visible and not window._shutdown_complete
        assert not any(action.isEnabled() for action in _actions(window.tray))
        with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
            completed = True
    assert not window.tray.visible


def test_cocoa_tunnel_uses_status_image_instead_of_native_check(
    launch, qtbot, monkeypatch
):
    window, log, _ = launch(
        recorded_call("status-campus-down"), recorded_call("status-campus-up")
    )
    monkeypatch.setattr(QApplication, "platformName", lambda: "cocoa")
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    holder = _command(window.tray, "vm").icon().pixmap(16)
    stop = _command(window.tray, "Stop vm").icon().pixmap(16)
    assert not stop.isNull() and stop.size() == holder.size()
    assert stop.toImage() != holder.toImage()
    connect = _entry(window.tray, _VM, "up")
    assert connect.text() == "campus"
    before = connect.icon().pixmap(16).toImage()
    assert not before.isNull()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    action = _entry(window.tray, _VM, "down")
    assert not action.isCheckable() and not action.icon().isNull()
    assert action.text() == "campus"
    assert action.icon().pixmap(16).toImage() != before
    action.trigger()
    prompt = connection_prompt(qtbot, window)
    assert prompt.defaultButton().text() == "Keep connected"
    prompt.reject()
    assert _calls(log) == [["config", "path", "--json"], _STATUS, _STATUS]


def test_show_in_dock_toggles_the_mac_policy(launch, qtbot, monkeypatch):
    from tunnelholder_gui.ui import settings

    monkeypatch.setattr(settings, "sys", Mock(platform="darwin"))
    monkeypatch.setattr(QApplication, "platformName", lambda: "cocoa")
    appkit = Mock(
        NSApplicationActivationPolicyAccessory=1, NSApplicationActivationPolicyRegular=0
    )
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    native = appkit.NSApplication.sharedApplication.return_value
    native.activationPolicy.side_effect = [1, 0, 1]
    window, _, _ = launch(recorded_call("status-campus-up", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    settings.open_settings(window)
    dock = window.findChild(QCheckBox, "showInDock")
    assert not dock.isChecked()
    apply = (
        dock.window()
        .findChild(QDialogButtonBox)
        .button(QDialogButtonBox.StandardButton.Apply)
    )
    for shown in (True, False):
        dock.click()
        apply.click()
        native.setActivationPolicy_.assert_called_with(0 if shown else 1)
        assert settings.read_settings().show_in_dock is shown
    dock.window().close()


def test_mac_dock_follows_close_and_reopen(launch, qtbot, monkeypatch):
    from tunnelholder_gui.ui import settings

    monkeypatch.setattr(QApplication, "platformName", lambda: "cocoa")
    appkit = Mock(
        NSApplicationActivationPolicyAccessory=1, NSApplicationActivationPolicyRegular=0
    )
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    native = appkit.NSApplication.sharedApplication.return_value
    native.isActive.return_value = True
    native.isHidden.return_value = False
    native.activationPolicy.side_effect = lambda: (
        native.setActivationPolicy_.call_args.args[0]
    )
    window, _, _ = launch(recorded_call("status-campus-up", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.apply_settings(replace(window.settings, show_in_dock=True))
    window.showMinimized()
    native.setActivationPolicy_.assert_called_with(0)
    window.showNormal()
    for reopen in (
        lambda: _command(window.tray, "Open TunnelHolder").trigger(),
        window._mac_reopen,
    ):
        window.close()
        assert window.isHidden() and window.tray.visible
        assert settings.read_settings().show_in_dock
        native.hide_.assert_called_with(None)
        native.setActivationPolicy_.assert_called_with(0)
        qtbot.waitUntil(lambda: native.setActivationPolicy_.call_args.args == (1,))
        native.isHidden.return_value = True
        reopen()
        native.unhideWithoutActivation.assert_called_with()
        native.isHidden.return_value = False
        assert window.isVisible()
        native.setActivationPolicy_.assert_called_with(0)

    window.close()
    window._mac_reopen()
    assert not window._dock_close.isActive()
    native.setActivationPolicy_.assert_called_with(0)
    native.isActive.return_value = False
    native.hide_.reset_mock()
    window.close()
    native.hide_.assert_not_called()
    native.setActivationPolicy_.assert_called_with(1)


def test_mac_helper_rechecks_duplicate_tunnels_and_keeps_confirmation(launch, qtbot):
    window, log, _ = launch(
        recorded_call("status-campus-two-holders"), recorded_call("status-campus-down")
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    bindings = MenuActions()
    menu = window.tray.menu
    rows = bindings.render(menu, window.latest_snapshot)["rows"]
    office = rows[menu.actions().index(_entry(window.tray, _OFFICE, "down"))]["token"]
    vm = rows[menu.actions().index(_entry(window.tray, _VM, "down"))]["token"]
    window.close()
    bindings.trigger(office)
    prompt = connection_prompt(qtbot, window)
    assert (
        "office" in prompt.text() and prompt.defaultButton().text() == "Keep connected"
    )
    prompt.reject()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    bindings.render(menu, window.latest_snapshot)
    bindings.trigger(office)
    bindings.trigger(vm)
    assert window._connection_prompt is None
    assert _calls(log) == [["config", "path", "--json"], _STATUS, _STATUS]


def test_mac_tokens_expire_on_failure_and_recovery(launch, qtbot):
    window, log, _ = launch(recorded_call("status-campus-down", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    tray = window.tray
    bindings = MenuActions()

    def tokens():
        rows = bindings.render(tray.menu, window.latest_snapshot)["rows"]
        return [
            rows[tray.menu.actions().index(action)]["token"]
            for action in (
                _entry(tray, ("holder", "vm"), "stop"),
                _entry(tray, _VM, "up"),
            )
        ]

    fresh = tokens()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    assert tokens() == fresh
    window.poller.poll_failed.emit(
        Result(commands.status(), None, None, "", [], "timeout", "Timed out.")
    )
    stale = tokens()
    for token in fresh:
        assert not bindings.trigger(token)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    tokens()
    for token in fresh + stale:
        assert not bindings.trigger(token)
    assert _calls(log) == [["config", "path", "--json"], _STATUS, _STATUS, _STATUS]


def test_dock_reopen_is_distinct_from_prompt_activation(
    launch, qtbot, monkeypatch, qapp
):
    monkeypatch.setattr(QApplication, "platformName", lambda: "cocoa")
    appkit = Mock(NSApplicationActivationPolicyRegular=0)
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    window, log, _ = launch(recorded_call("status-campus-up", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.apply_settings(replace(window.settings, show_in_dock=True))
    window.close()
    qapp.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    assert window.isHidden()
    _entry(window.tray, _VM, "down").trigger()
    prompt = connection_prompt(qtbot, window)
    qapp.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    assert window.isHidden() and prompt.isVisible()
    prompt.reject()
    assert _calls(log) == [["config", "path", "--json"], _STATUS]
    window._mac_reopen()
    assert window.isVisible()


def test_mac_window_fallback_gets_regular_policy_without_changing_settings(
    launch, qtbot, monkeypatch
):
    monkeypatch.setattr(QApplication, "platformName", lambda: "cocoa")
    appkit = Mock(
        NSApplicationActivationPolicyRegular=0, NSApplicationActivationPolicyAccessory=1
    )
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    native = appkit.NSApplication.sharedApplication.return_value
    native.activationPolicy.side_effect = [1, 0]
    window, _, _ = launch(recorded_call("status-campus-up", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.close()
    assert window.isHidden()
    window._menu_unavailable()
    native.setActivationPolicy_.assert_called_with(0)
    assert window.isVisible() and window.tray is None
    assert not window.settings.show_in_dock
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        window.close()
    assert window.isHidden()
