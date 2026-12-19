import json

import pytest
from fake_th.script import load_recording, recorded_call
from PySide6.QtCore import QPoint, QSignalBlocker, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTextEdit, QWidget

from tunnelholder_gui.ui.window import Window

from .confirmation import confirm_button, confirm_disconnect, connection_prompt

_TIMEOUT = 10000
_STATUS = ["status", "--json"]
_CHECK = ["config", "check", "--json"]
_PATH = ["config", "path", "--json"]
_CAMPUS_VM = ("tunnel", "campus", "vm")


def _calls(log):
    return [entry["argv"] for entry in log() if "argv" in entry]


def _visible(parent, text):
    return [
        button
        for button in parent.findChildren(QPushButton)
        if button.text() == text and button.isVisible()
    ]


def _config_link(window):
    return window.findChild(QPushButton, "configFilename")


def _config_popup(window):
    _config_link(window).click()
    popup = window.findChild(QWidget, "anchoredPopup")
    assert popup.isVisible()
    return popup


def _config_action(window, text):
    return _visible(_config_popup(window), text)[0]


def _text(window):
    return "\n".join(
        label.text() for label in window.findChildren(QLabel) if label.isVisible()
    )


@pytest.fixture
def launch(qtbot, fake_th, tmp_path, monkeypatch):
    path = tmp_path / ".config/tunnelholder/config.toml"
    path.parent.mkdir(parents=True)
    opened = []
    desktop_calls = []
    monkeypatch.setattr(
        QDesktopServices,
        "openUrl",
        lambda url: desktop_calls.append(url) or False,
    )

    def make(*steps, exists=True):
        if exists:
            path.write_text("[holder.vm]\nkind = 'lima'\n", encoding="utf-8")
        program, log = fake_th(*steps)
        window = Window(program=program)
        opened.append(window)
        window.show()
        return window, log, path, desktop_calls

    yield make
    for window in opened:
        window.poller.shutdown()
        assert window.runner.shutdown(grace=5)
        if not window._shutdown_complete:
            with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
                window.request_quit()


def test_missing_configuration_create_then_watch(launch, qtbot):
    window, log, path, desktop = launch(
        recorded_call("config-path-missing"),
        recorded_call("config-init-new"),
        recorded_call("config-path-existing"),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down"),
        recorded_call("config-check-passing"),
        exists=False,
    )
    qtbot.waitUntil(lambda: _config_link(window).isVisible(), timeout=_TIMEOUT)
    assert not path.exists()
    assert "choose the configuration filename below" in _text(window)
    assert "immediately checks the example holders" in _text(window)
    assert _config_link(window).text() == "config.toml"
    assert "office-vm over SSH" in _text(window)
    assert _calls(log) == [_PATH]
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _config_action(window, "Create configuration").click()
        path.touch()
    assert _calls(log) == [_PATH, ["config", "init"], _PATH, _STATUS]
    assert str(path) == window.config_path
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as saved:
        path.write_text("# saved", encoding="utf-8")
    assert saved.args[0].generation == 1 and saved.args[1] == []
    qtbot.waitUntil(
        lambda: "Configuration is valid." in _text(window), timeout=_TIMEOUT
    )
    assert _CHECK in _calls(log) and desktop == []


def test_failed_config_init_shows_stderr_and_keeps_create(launch, qtbot):
    window, log, _path, desktop = launch(
        recorded_call("config-path-missing"),
        recorded_call("config-init-existing"),
        exists=False,
    )
    qtbot.waitUntil(lambda: _config_link(window).isVisible(), timeout=_TIMEOUT)
    _config_action(window, "Create configuration").click()
    qtbot.waitUntil(
        lambda: "configuration already exists" in _text(window), timeout=_TIMEOUT
    )
    assert "Could not create the configuration" in _text(window)
    assert _config_action(window, "Create configuration").isEnabled()
    qtbot.keyClick(QApplication.activePopupWidget(), Qt.Key.Key_Escape)
    assert _calls(log) == [_PATH, ["config", "init"]] and desktop == []


def test_watch_at_start_and_reattach_after_atomic_save(launch, qtbot):
    window, log, path, desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", repeat=True),
        recorded_call("config-check-passing", repeat=True),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    replacement = path.with_suffix(".new")
    replacement.write_text("# atomically replaced", encoding="utf-8")
    assert str(path) in window._watcher.files()
    for generation in (1, 2):
        with qtbot.waitSignal(
            window.actions.targets_changed, timeout=_TIMEOUT
        ) as invalidated:
            if generation == 1:
                replacement.replace(path)
            else:
                path.write_text("# saved through replacement", encoding="utf-8")
        assert invalidated.args == [False]
        assert not window.actions.targets_valid()
        assert "Configuration changed: refreshing" in _text(window)
        with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as fresh:
            pass
        assert fresh.args[0].generation == generation and fresh.args[1] == []
        assert str(path) in window._watcher.files()
        qtbot.waitUntil(
            lambda expected=generation: _calls(log).count(_CHECK) == expected,
            timeout=_TIMEOUT,
        )
    assert desktop == []
    qtbot.waitUntil(lambda: not window._checking_config, timeout=_TIMEOUT)


def test_save_removes_offer_and_holds_actions_through_the_old_poll(launch, qtbot):
    initial = recorded_call("tunnel-office-sudo-no-input")
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    old = recorded_call("tunnel-office-sudo-no-input", delay=1.2)
    fresh = recorded_call("tunnel-office-sudo-no-input", delay=0.2, repeat=True)
    window, log, path, desktop = launch(
        recorded_call("config-path-existing"),
        initial,
        old,
        fresh,
        failure,
        failure,
        recorded_call("config-check-passing"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _visible(window, "Connect")[0].click()
    qtbot.waitUntil(lambda: bool(_visible(window, "Run in terminal")), timeout=_TIMEOUT)
    terminal_button = _visible(window, "Run in terminal")[0]
    old_connect = _visible(window, "Connect")[0]
    qtbot.waitUntil(lambda: _calls(log).count(_STATUS) == 2, timeout=_TIMEOUT)
    observed = []

    def observe(snapshot, _changes):
        observed.append(snapshot.generation)
        if snapshot.generation == 0:
            assert not old_connect.isEnabled()
            old_connect.click()
            assert _calls(log).count(failure["argv"]) == 1

    window.poller.polled.connect(observe)
    with qtbot.waitSignal(
        window.actions.targets_changed, timeout=_TIMEOUT
    ) as invalidated:
        path.write_text("# redirection saved", encoding="utf-8")
    assert invalidated.args == [False]
    assert _visible(window, "Run in terminal") == []
    assert not terminal_button.isEnabled()
    assert "Action from the previous configuration failed" in _text(window)
    action_buttons = [
        button
        for button in window.findChildren(QPushButton)
        if button.property("rowControl")
    ]
    assert action_buttons and all(not button.isEnabled() for button in action_buttons)
    old_connect.click()
    qtbot.waitUntil(lambda: observed == [0, 1], timeout=_TIMEOUT)
    assert _calls(log).count(failure["argv"]) == 1 and desktop == []
    assert window.actions.targets_valid()
    current_connect = _visible(window, "Connect")[0]
    assert current_connect is not old_connect and current_connect.isEnabled()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        current_connect.click()
    assert _calls(log).count(failure["argv"]) == 2


@pytest.mark.parametrize(
    ("case", "problem"),
    [
        ("status-missing-config", "configuration file is missing"),
        ("status-unavailable", "Could not observe any status."),
    ],
)
def test_config_and_unavailable_status_banners(launch, qtbot, case, problem):
    window, _log, _path, _desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call(case),
    )
    qtbot.waitUntil(lambda: problem in _text(window), timeout=_TIMEOUT)
    if case == "status-missing-config":
        assert "Configuration error" in _text(window)
        assert not _visible(window, "Check configuration")
        assert _config_action(window, "Check configuration").isEnabled()
        qtbot.keyClick(QApplication.activePopupWidget(), Qt.Key.Key_Escape)
    else:
        assert "Status unavailable" in _text(window)
        window.focus_row(("holder", "office"))
        holder = window.findChild(QWidget, "row:holder:office")
        assert holder.isVisible()
        [check] = [
            button
            for button in holder.findChildren(QPushButton, "rowInfo")
            if button.isVisible() and button.property("rowControl") == "why"
        ]
        assert check.isEnabled() and "office" in check.accessibleName()


@pytest.mark.parametrize("stage", ["path", "status"])
@pytest.mark.parametrize("failure", ["version-unsupported", "not-installed"])
def test_compatibility_banner_and_disabled_actions(launch, qtbot, stage, failure):
    bad = recorded_call(
        "config-path-existing" if stage == "path" else "status-campus-up"
    )
    if failure == "version-unsupported":
        envelope = json.loads(bad["stdout"])
        envelope["tunnelholder"] = "99.0.0"
        bad["stdout"] = json.dumps(envelope)
        expected = "Install matching versions"
    else:
        bad.update(exit=1, stdout="", stderr=["No module named tunnelholder"])
        expected = "Install tunnelholder in the GUI"
    steps = (
        [bad]
        if stage == "path"
        else [
            recorded_call("config-path-existing"),
            recorded_call("status-campus-up"),
            bad,
        ]
    )
    window, log, _, _ = launch(*steps)
    if stage == "status":
        with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
            pass
        assert _visible(window, "Disconnect")[0].isEnabled()
        window.refresh()
    qtbot.waitUntil(lambda: expected in _text(window), timeout=_TIMEOUT)
    if stage == "path":
        assert _calls(log) == [_PATH] and window.latest_snapshot is None
    else:
        assert (
            _visible(window, "Disconnect")
            and not _visible(window, "Disconnect")[0].isEnabled()
        )
    assert not _visible(window, "Diagnose")[0].isEnabled()


def test_open_configuration_failure_has_copyable_path(launch, qtbot):
    window, log, path, desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call("status-campus-up"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _config_action(window, "Open configuration").click()
    assert desktop[0].toLocalFile() == str(path)
    assert "Could not open the configuration" in _text(window)
    _visible(window, "Copy")[0].click()
    assert QApplication.clipboard().text() == str(path)
    assert _calls(log) == [_PATH, _STATUS]


@pytest.mark.parametrize("save_first", [True, False])
def test_saved_target_is_refused_before_queued_watcher_signal(
    launch, qtbot, save_first
):
    scenario = "tunnel-office-sudo-no-input"
    window, log, path, _desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call(scenario, repeat=True),
        recorded_call(scenario, 1),
        recorded_call("config-check-passing"),
    )
    config = load_recording(scenario)["configuration"]
    path.write_text(config, encoding="utf-8")
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    connect = _visible(window, "Connect")[0]
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT) as fresh:
        if not save_first:
            connect.click()
        path.write_text(config.replace("alice@office", "alice@vm"), encoding="utf-8")
        if save_first:
            assert connect.isEnabled()
            connect.click()
            assert not connect.isEnabled()
    assert fresh.args[0].generation == 1
    qtbot.waitUntil(lambda: not window.runner.action_running, timeout=_TIMEOUT)
    assert all(argv[0] != "tunnel" for argv in _calls(log))
    qtbot.waitUntil(lambda: not window._checking_config, timeout=_TIMEOUT)


def test_disconnect_confirmation_rechecks_save_before_dispatch(launch, qtbot):
    status = recorded_call("status-campus-up", repeat=True)
    down = recorded_call("tunnel-vm-no-input", 2)
    window, log, path, _ = launch(
        recorded_call("config-path-existing"),
        status,
        recorded_call("config-check-passing"),
        down,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _visible(window, "Disconnect")[0].click()
    prompt = connection_prompt(qtbot, window)
    with QSignalBlocker(window._watcher):
        path.write_text("[holder.vm]\nkind = 'lima'\n# saved\n", encoding="utf-8")
        with qtbot.waitSignal(
            window.actions.targets_changed, timeout=_TIMEOUT
        ) as changed:
            confirm_button(prompt).click()
    assert changed.args == [False]
    assert not window.actions.busy(_CAMPUS_VM)
    assert down["argv"] not in _calls(log)
    qtbot.waitUntil(lambda: window.actions.targets_valid(), timeout=_TIMEOUT)
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _visible(window, "Disconnect")[0].click()
        confirm_disconnect(qtbot, window)
    assert finished.args[:2] == [_CAMPUS_VM, "down"]
    assert _calls(log).count(down["argv"]) == 1


def test_invalid_save_clears_validation_and_keeps_cancel(launch, qtbot):
    action = recorded_call("tunnel-vm-no-input", wait_signal=True)
    check = recorded_call("config-check-failing", delay=0.6)
    status = recorded_call("status-missing-config", repeat=True)
    envelope = json.loads(status["stdout"])
    envelope["problems"] = json.loads(check["stdout"])["problems"]
    status["stdout"] = json.dumps(envelope)
    window, log, path, _desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call("status-campus-down"),
        recorded_call("config-check-passing"),
        action,
        status,
        check,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _config_action(window, "Check configuration").click()
    qtbot.waitUntil(
        lambda: "Configuration is valid." in _text(window), timeout=_TIMEOUT
    )
    _visible(window, "Connect")[0].click()
    qtbot.waitUntil(lambda: action["argv"] in _calls(log), timeout=_TIMEOUT)
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        path.write_text(
            load_recording("config-check-failing")["configuration"], encoding="utf-8"
        )
    assert "Configuration error" in _text(window)
    assert "Configuration is valid." not in _text(window)
    qtbot.waitUntil(lambda: not window._checking_config, timeout=_TIMEOUT)
    assert _text(window).count("holder.vm.kind") == 1
    assert not window.actions.targets_valid()
    assert not _visible(window, "Stop")[0].isEnabled()
    cancel = _visible(window, "Cancel")[0]
    assert cancel.isEnabled()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        cancel.click()
    assert finished.args[0] == _CAMPUS_VM and finished.args[2].failure == "cancelled"


def test_refresh_after_config_move_offers_create_then_recovers(launch, qtbot):
    action = recorded_call("tunnel-vm-no-input", wait_signal=True)
    window, log, path, _desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call("status-campus-down"),
        action,
        recorded_call("status-missing-config"),
        recorded_call("config-check-failing"),
        recorded_call("config-path-missing"),
        recorded_call("config-path-existing"),
        recorded_call("status-campus-up", repeat=True),
        recorded_call("config-check-passing", repeat=True),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _visible(window, "Connect")[0].click()
    qtbot.waitUntil(lambda: action["argv"] in _calls(log), timeout=_TIMEOUT)
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        moved = path.rename(path.with_suffix(".saved"))
    _visible(window, "Refresh")[0].click()
    qtbot.waitUntil(
        lambda: _visible(window, "Refresh")[0].isEnabled(), timeout=_TIMEOUT
    )
    assert _calls(log).count(_PATH) == 2
    assert _config_action(window, "Create configuration").isEnabled()
    qtbot.keyClick(QApplication.activePopupWidget(), Qt.Key.Key_Escape)
    assert not window.actions.targets_valid() and not _visible(window, "Stop")
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _visible(window, "Cancel")[0].click()
    assert finished.args[2].failure == "cancelled"
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        moved.rename(path)
        _visible(window, "Refresh")[0].click()
    assert _calls(log).count(_STATUS) == 3
    assert str(path) in window._watcher.files()
    assert _config_action(window, "Open configuration").isEnabled()
    assert _visible(window, "Disconnect")[0].isEnabled()


def test_configuration_popup_keyboard_copy_and_outside_dismissal(
    launch, qtbot, tmp_path
):
    custom = "équipe & lab.toml"
    long_component = "campus" * 32
    path = tmp_path / long_component / long_component / "Équipe lab" / custom
    path.parent.mkdir(parents=True)
    path.touch()
    locate = recorded_call("config-path-existing")
    envelope = json.loads(locate["stdout"])
    envelope["data"]["path"] = str(path)
    locate["stdout"] = json.dumps(envelope)
    window, log, _, desktop = launch(locate, recorded_call("status-campus-up"))
    window.resize(660, 435)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    link = _config_link(window)
    assert link.text().replace("&&", "&") == custom
    assert custom in link.accessibleName()
    assert "Show configuration" in link.toolTip()
    assert str(path) not in _text(window)
    assert not _visible(window, "Open configuration")
    assert not _visible(window, "Check configuration")
    link.setFocus()
    qtbot.keyClick(link, Qt.Key.Key_Space)
    popup = QApplication.activePopupWidget()
    assert popup.objectName() == "anchoredPopup"
    assert popup.y() < link.mapToGlobal(QPoint()).y()
    edit = popup.findChild(QTextEdit)
    assert edit.isReadOnly() and edit.hasFocus()
    open_button = _visible(popup, "Open configuration")[0]
    check_button = _visible(popup, "Check configuration")[0]
    assert open_button.y() == check_button.y()
    assert abs(open_button.width() - check_button.width()) <= 1
    displayed = "~/" + str(path.relative_to(tmp_path))
    assert edit.toPlainText() == displayed
    assert edit.lineWrapMode() == QTextEdit.LineWrapMode.NoWrap
    assert edit.horizontalScrollBar().maximum() > 0
    assert edit.verticalScrollBar().maximum() == 0
    qtbot.keyClick(edit, Qt.Key.Key_A, modifier=Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(edit, Qt.Key.Key_C, modifier=Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text() == displayed
    _visible(popup, "Copy path")[0].click()
    assert QApplication.clipboard().text() == str(path)
    qtbot.keyClick(edit, Qt.Key.Key_Escape)
    assert not popup.isVisible() and link.hasFocus()
    assert _config_popup(window) is popup
    QTest.mouseClick(
        window.windowHandle(), Qt.MouseButton.LeftButton, pos=QPoint(12, 12)
    )
    assert not popup.isVisible()
    assert _calls(log) == [_PATH, _STATUS] and desktop == []


def test_open_popup_tracks_validation_across_a_save(launch, qtbot):
    check = recorded_call("config-check-passing", delay=0.5)
    window, log, path, desktop = launch(
        recorded_call("config-path-existing"),
        recorded_call("status-campus-up", repeat=True),
        check,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    popup = _config_popup(window)
    [action] = _visible(popup, "Check configuration")
    assert action.isEnabled()
    with qtbot.waitSignal(window.actions.targets_changed, timeout=_TIMEOUT):
        path.write_text("# saved", encoding="utf-8")
    assert popup.isVisible() and not action.isEnabled()
    qtbot.waitUntil(lambda: action.isEnabled(), timeout=_TIMEOUT)
    assert popup.isVisible()
    assert _calls(log).count(_CHECK) == 1 and desktop == []
    assert "Configuration is valid." in _text(window)
