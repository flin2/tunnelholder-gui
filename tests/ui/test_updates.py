import json
from unittest.mock import Mock

import pytest
from fake_th.script import recorded_call
from packaging.version import Version
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QWidget,
)

from tunnelholder_gui.ui import updates

from . import test_window
from .confirmation import confirm_button, connection_prompt
from .test_window import _button, _calls, _control, _row

start = test_window.start

_KEY = ("holder", "vm")
_UPDATE = ["holder", "update", "vm"]


def status(state="mismatch", version="0.1.1", kind="ssh"):
    step = recorded_call("status-vm-unreachable")
    doc = json.loads(step["stdout"])
    doc["data"]["holders"][0].update(state=state, version=version, kind=kind)
    step["stdout"] = json.dumps(doc)
    return step


def update(code=0):
    return dict(
        argv=_UPDATE,
        env={},
        exit=code,
        stdout="",
        stderr=["install failed"] if code else [],
    )


def show_holder(start, qtbot, *steps):
    window, log = start(*steps)
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        pass
    _button(window, "Holders").click()
    return window, log, _row(window, _KEY)


def test_confirm_and_verify(start, qtbot):
    window, log, row = show_holder(
        start, qtbot, status(), update(), status("running", "0.4.0"), status()
    )
    button = _control(row, "update")
    assert button.isVisible()
    button.click()
    prompt = connection_prompt(qtbot, window, "updateHolderPrompt")
    assert "0.1.1" in prompt.text() and "0.4.0" in prompt.text()
    assert prompt.defaultButton().text() == "Cancel"
    prompt.reject()
    assert _UPDATE not in _calls(log)
    button.click()
    prompt = connection_prompt(qtbot, window, "updateHolderPrompt")
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        confirm_button(prompt).click()
    assert _calls(log)[-2:] == [_UPDATE, ["status", "--json"]]
    assert "Verified TunnelHolder 0.4.0 on vm" in window.log.view.toPlainText()
    assert not any(
        b.isVisible() and b.text() == "Update" for b in row.findChildren(QPushButton)
    )
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        window.refresh()
    assert _control(row, "update").isEnabled()
    assert not any(
        label.isVisible() and "Verified" in label.text()
        for label in row.findChildren(QLabel)
    )


@pytest.mark.parametrize(
    "code,message", [(1, "install failed"), (0, "Could not verify")]
)
def test_failure_or_unchanged_version(start, qtbot, code, message):
    window, log, row = show_holder(start, qtbot, status(), update(code), status())
    _control(row, "update").click()
    prompt = connection_prompt(qtbot, window, "updateHolderPrompt")
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        confirm_button(prompt).click()
    assert message in window.log.view.toPlainText()
    assert message in " ".join(
        label.text() for label in row.findChildren(QLabel) if label.isVisible()
    )
    assert _calls(log).count(_UPDATE) == 1


def test_compatible_holder_update_in_popover_and_stale_confirmation(start, qtbot):
    window, log, row = show_holder(
        start,
        qtbot,
        status("running", "0.3.9", "lima"),
        status("running", "0.4.0", "lima"),
    )
    row.findChild(QPushButton, "rowInfo").click()
    popup = QApplication.activePopupWidget()
    _button(popup, "Update").click()
    prompt = connection_prompt(qtbot, window, "updateHolderPrompt")
    assert "Tailscale" in prompt.informativeText()
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        window.refresh()
    assert not any(box.isVisible() for box in window.findChildren(QMessageBox))
    assert _UPDATE not in _calls(log)


def test_config_change_retires_update_even_with_the_same_holder_name(start, qtbot):
    window, log, row = show_holder(start, qtbot, status(), status())
    _control(row, "update").click()
    prompt = connection_prompt(qtbot, window, "updateHolderPrompt")
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        window.actions.config_changed()
        assert not prompt.isVisible()
    assert _UPDATE not in _calls(log)
    assert _control(row, "update").isEnabled()


@pytest.mark.parametrize(
    "step",
    [
        status("running", "0.4.0"),
        status(version="0.5.0"),
        status(version=None),
        status(version="bad"),
        status(kind="local"),
        status("unreachable"),
    ],
)
def test_no_unsafe_update(start, qtbot, step):
    window, log, row = show_holder(start, qtbot, step)
    assert not window._action_enabled(_KEY, "update")
    assert window.actions.run(_KEY, "update") is None
    assert _UPDATE not in _calls(log)


def files():
    return json.dumps(
        {
            "files": [
                {"filename": "tunnelholder-0.4.2.tar.gz"},
                {"filename": "tunnelholder-0.4.3-py3-none-any.whl"},
                {"filename": "tunnelholder-0.4.4.tar.gz", "yanked": ""},
                {"filename": "tunnelholder-0.4.10.tar.gz", "requires-python": ">=4"},
                {"filename": "tunnelholder-0.4.11rc1.tar.gz"},
                {"filename": "tunnelholder-0.5.0.tar.gz"},
            ]
        }
    ).encode()


def test_release_selection():
    assert updates.latest_release(files(), "tunnelholder") == Version("0.4.3")
    reply = Mock()
    reply.error.return_value = QNetworkReply.NetworkError.NoError
    reply.readAll.return_value = files()
    assert "Update available" in updates._status(reply, "tunnelholder", "0.4.0", {})
    reply.readAll.return_value = b"invalid"
    assert "Could not" in updates._status(reply, "tunnelholder", "0.4.0", {})
    reply.error.return_value = QNetworkReply.NetworkError.TimeoutError
    assert "failed" in updates._status(reply, "tunnelholder", "0.4.0", {})


def test_release_needs_a_compatible_wheel_or_source_archive():
    files = [
        {"filename": "tunnelholder_gui-0.1.1-py3-none-any.whl"},
        {"filename": "tunnelholder_gui-0.1.2-cp310-cp310-win_amd64.whl"},
    ]

    def latest():
        data = json.dumps({"files": files}).encode()
        return updates.latest_release(data, "tunnelholder-gui")

    assert latest() == Version("0.1.1")
    files.append({"filename": "tunnelholder_gui-0.1.2.tar.gz"})
    assert latest() == Version("0.1.2")


def test_manual_check(start, qtbot, monkeypatch):
    calls = []
    monkeypatch.setattr(
        updates.UpdateDialog,
        "_check",
        lambda self, package, installed, status: calls.append(package),
    )
    window, _, _ = show_holder(start, qtbot, status())
    assert not calls
    next(
        action
        for action in QWidget.actions(window)
        if action.text() == "Check for Updates..."
    ).trigger()
    dialog = window.findChild(updates.UpdateDialog)
    assert calls == ["tunnelholder-gui", "tunnelholder"]
    assert not dialog.restart.isEnabled()
    assert not dialog.findChild(QLineEdit).isVisible()
    _button(dialog, "Show Command").click()
    assert dialog.findChild(QLineEdit).isVisible()
    manager = dialog.findChild(QComboBox)
    manager.setCurrentText("pipx")
    assert dialog.findChild(QLineEdit).text() == "pipx upgrade tunnelholder-gui"
    manager.setCurrentText("uv")
    _button(dialog, "Copy command").click()
    assert QApplication.clipboard().text() == "uv tool upgrade tunnelholder-gui"
    _button(dialog, "Hide Command").click()
    assert not dialog.findChild(QLineEdit).isVisible()
    dialog.close()


@pytest.mark.parametrize("code", [0, 1])
def test_update_blocks_tunnel_actions_until_verification(start, qtbot, code):
    initial = recorded_call("status-campus-up")
    data = json.loads(initial["stdout"])
    data["data"]["holders"][0]["version"] = "0.3.9"
    initial["stdout"] = json.dumps(data)
    failed_poll = dict(initial, exit=1, stdout="")
    window, log, row = show_holder(
        start,
        qtbot,
        initial,
        update(code),
        failed_poll,
        recorded_call("status-campus-up"),
    )
    row.findChild(QPushButton, "rowInfo").click()
    _button(QApplication.activePopupWidget(), "Update").click()
    prompt = connection_prompt(qtbot, window, "updateHolderPrompt")
    tunnel = ("tunnel", "campus", "vm")
    with qtbot.waitSignal(window.poller.poll_failed, timeout=10000):
        confirm_button(prompt).click()
        assert not window._action_enabled(tunnel, "reconnect")
        assert window.actions.run(tunnel, "reconnect") is None
    assert _calls(log)[-2:] == [_UPDATE, ["status", "--json"]]
    assert not window._action_enabled(tunnel, "reconnect")
    assert window.actions.run(tunnel, "reconnect") is None
    with qtbot.waitSignal(window.poller.polled, timeout=10000):
        window.refresh()
    assert window._action_enabled(tunnel, "reconnect")


@pytest.mark.parametrize("manager", ["uv", "pipx"])
def test_update_waits_for_idle_and_clean_shutdown(start, qtbot, monkeypatch, manager):
    from tunnelholder_gui import _upgrade

    monkeypatch.setattr(_upgrade, "installer", lambda prefix: manager)
    monkeypatch.setattr(_upgrade, "executable", lambda name: "/bin/" + name)
    monkeypatch.setattr(updates.UpdateDialog, "_check", lambda *args: None)
    helper = Mock()
    spawn = Mock(return_value=helper)
    monkeypatch.setattr(_upgrade, "start", spawn)
    window, _, _ = show_holder(start, qtbot, status())
    dialog = updates.UpdateDialog(window)
    dialog.show()
    assert not dialog.restart.isEnabled()
    dialog.targets["tunnelholder-gui"] = "0.2.0"
    dialog.pending = 0
    dialog._refresh()
    assert dialog.restart.isEnabled()
    window._busy.add(_KEY)
    try:
        dialog.restart.click()
        assert "progress" in dialog.note.text()
        assert not window._quitting
        spawn.assert_not_called()
    finally:
        window._busy.remove(_KEY)

    spawn.side_effect = OSError()
    dialog.restart.click()
    assert not window._quitting and dialog.isVisible()
    spawn.side_effect = None
    with qtbot.waitSignal(window.quit_finished, timeout=10000):
        dialog.restart.click()
        assert window._quitting
        helper.stdin.write.assert_not_called()
    spawn.assert_called_with(manager, {"tunnelholder-gui": "0.2.0"})
    helper.stdin.write.assert_called_once_with(b"1")
    helper.stdin.close.assert_called_once()


def test_missing_installer_stays_manual(start, qtbot, monkeypatch):
    monkeypatch.setattr(updates.UpdateDialog, "_check", lambda *args: None)
    monkeypatch.setattr(updates._upgrade, "installer", lambda prefix: None)
    window, _, _ = show_holder(start, qtbot, status())
    dialog = updates.UpdateDialog(window)
    dialog.targets["tunnelholder"] = "0.4.2"
    dialog.pending = 0
    dialog._refresh()
    assert not dialog.restart.isEnabled()
    assert "Show Command" in dialog.note.text()
