import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_th.script import recorded_call
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)

from tunnelholder_gui import handoff
from tunnelholder_gui.ui import settings
from tunnelholder_gui.ui.main import DesktopWindow
from tunnelholder_gui.ui.settings import (
    Settings,
    configure_settings_names,
    read_settings,
    write_settings,
)

from .confirmation import confirm_disconnect

_TIMEOUT = 10000
_LINUX_TERMINALS = [
    "auto",
    "x-terminal-emulator",
    "gnome-terminal",
    "ptyxis",
    "konsole",
    "xfce4-terminal",
    "xterm",
    "custom",
]
_KEYS = {
    "poll/interval",
    "notifications/enabled",
    "terminal/linux",
    "terminal/linux_custom",
    "terminal/macos",
    "macos/show_in_dock",
}


@pytest.fixture(autouse=True)
def restore_application_names(qapp):
    organization_name = qapp.organizationName()
    application_name = qapp.applicationName()
    try:
        yield
    finally:
        qapp.setOrganizationName(organization_name)
        qapp.setApplicationName(application_name)


@pytest.fixture
def launch(qtbot, fake_th, tmp_path):
    path = tmp_path / ".config/tunnelholder/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text("[holder.vm]\nkind = 'lima'\n", encoding="utf-8")
    opened = []

    def make(*steps):
        program, log = fake_th(
            recorded_call("config-path-existing", repeat=True), *steps
        )
        before = {path for path in tmp_path.rglob("*") if path.is_file()}
        window = DesktopWindow(program=program)
        opened.append(window)
        window.show()
        return window, log, before

    yield make
    for window in opened:
        if window.isVisible():
            with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
                window.request_quit()


def _open_dialog(window):
    action = next(
        action for action in QWidget.actions(window) if action.text() == "Settings..."
    )
    action.trigger()
    dialog = window.findChild(QDialog, "settingsDialog")
    assert dialog is not None and dialog.isVisible()
    return dialog


def _apply(dialog):
    dialog.findChild(QDialogButtonBox).button(
        QDialogButtonBox.StandardButton.Apply
    ).click()


def _visible_button(window, text):
    return next(
        button
        for button in window.findChildren(QPushButton)
        if button.isVisible() and button.text() == text
    )


def test_defaults_create_no_file():
    configure_settings_names()
    log = []
    assert read_settings(log.append) == Settings(30, True, "auto", "", "Terminal")
    assert log == []
    assert not Path(QSettings().fileName()).exists()


def test_all_keys_round_trip_in_a_fresh_process():
    configure_settings_names()
    prefix = 'terminal --title "Tunnel Holder" -e'
    expected = Settings(3600, False, "custom", prefix, "iTerm2", True)
    assert write_settings(expected)
    store = QSettings()
    assert set(store.allKeys()) == _KEYS
    assert type(store.value("poll/interval")) is int
    assert type(store.value("notifications/enabled")) is bool
    assert store.value("macos/show_in_dock") is True
    for key in _KEYS.difference(
        {"poll/interval", "notifications/enabled", "macos/show_in_dock"}
    ):
        assert isinstance(store.value(key), str)
    assert read_settings() == expected

    env = {**os.environ, "QT_QPA_PLATFORM": "unavailable-test-plugin"}
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os
import sys
from PySide6.QtCore import QCoreApplication, QSettings
from tunnelholder_gui.ui.settings import (
    Settings,
    configure_settings_names,
    read_settings,
)

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(
    QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.environ["XDG_CONFIG_HOME"]
)
configure_settings_names()
assert QCoreApplication.instance() is None
log = []
expected = Settings(3600, False, "custom", sys.argv[1], "iTerm2", True)
assert read_settings(log.append) == expected
assert log == []
assert "PySide6.QtWidgets" not in sys.modules
""",
            prefix,
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("poll/interval", True),
        ("poll/interval", 30.0),
        ("poll/interval", 9),
        ("poll/interval", 3601),
        ("poll/interval", "10.0"),
        ("notifications/enabled", 1),
        ("notifications/enabled", "yes"),
        ("terminal/linux", 42),
        ("terminal/linux", "Terminal"),
        ("terminal/linux_custom", ["xterm", "-e"]),
        ("terminal/linux_custom", 'xterm "unclosed'),
        ("terminal/macos", False),
        ("terminal/macos", "xterm"),
    ],
)
def test_invalid_value_uses_default_and_logs_key(key, value):
    configure_settings_names()
    store = QSettings()
    store.setValue(key, value)
    store.sync()
    log = []
    assert read_settings(log.append) == Settings()
    assert log == [f"Invalid setting {key}. Using the default."]


def test_bad_stored_values_are_logged_once_at_startup(launch, qapp, qtbot):
    configure_settings_names()
    store = QSettings()
    for key in _KEYS:
        store.setValue(
            key, "invalid-stored-value" if key != "terminal/linux_custom" else '"'
        )
    store.sync()
    qapp.setOrganizationName("previous-organization")
    qapp.setApplicationName("previous-application")

    window, _, _ = launch(recorded_call("status-campus-up"))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    assert window.settings == Settings()
    assert qapp.organizationName() == "tunnelholder"
    assert qapp.applicationName() == "tunnelholder-gui"
    lines = window.log.view.toPlainText().splitlines()
    assert {line for line in lines if line.startswith("Invalid setting")} == {
        f"Invalid setting {key}. Using the default." for key in _KEYS
    }
    assert sum(line.startswith("Invalid setting") for line in lines) == len(_KEYS)
    assert "invalid-stored-value" not in "\n".join(lines)


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_apply_updates_desktop_preferences_and_terminal(
    platform, launch, qtbot, monkeypatch
):
    monkeypatch.setattr(settings, "sys", SimpleNamespace(platform=platform))
    configure_settings_names()
    original = Settings(41, True, "ptyxis", "xterm -e", "Terminal")
    assert write_settings(original)
    check = recorded_call("tunnel-office-sudo-no-input", repeat=True)
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    window, _, _ = launch(check, failure)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    assert window.poller._timer.interval() == 41000

    dialog = _open_dialog(window)
    terminal = dialog.findChild(QComboBox)
    prefix = dialog.findChild(
        QLineEdit, options=Qt.FindChildOption.FindDirectChildrenOnly
    )
    interval = dialog.findChild(QSpinBox)
    notifications = dialog.findChild(QCheckBox)
    assert interval.value() == 41 and notifications.isChecked()
    assert (interval.minimum(), interval.maximum()) == (10, 3600)
    custom = 'terminal --title "Tunnel Holder" -e'
    if platform == "linux":
        assert [
            terminal.itemData(i) for i in range(terminal.count())
        ] == _LINUX_TERMINALS
        assert terminal.currentData() == "ptyxis"
        assert not prefix.isEnabled()
        terminal.setCurrentIndex(terminal.findData("custom"))
        assert prefix.isEnabled()
        assert prefix.echoMode() == QLineEdit.EchoMode.Normal
        prefix.setText(custom)
        expected = Settings(72, False, "custom", custom, "Terminal")
        selected_executable = "terminal"
        expected_prefix = ("/example/terminal", "--title", "Tunnel Holder", "-e")
    else:
        assert [terminal.itemText(i) for i in range(terminal.count())] == [
            "Terminal",
            "iTerm2",
        ]
        assert prefix is None
        terminal.setCurrentText("iTerm2")
        expected = Settings(72, False, "ptyxis", "xterm -e", "iTerm2")
        selected_executable = "osascript"
        expected_prefix = ("/example/osascript",)

    interval.setValue(72)
    notifications.setChecked(False)
    _apply(dialog)
    assert window.settings == read_settings() == expected
    assert window.poller._timer.interval() == 72000
    interval.setValue(73)
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible()
    assert window.settings == read_settings() == expected

    choose = handoff.choose
    choices = []
    launches = []

    def choose_terminal(setting, custom="", platform=platform):
        choices.append((setting, custom, platform))
        return choose(
            setting,
            custom,
            platform,
            which=lambda name: (
                f"/example/{name}" if name == selected_executable else None
            ),
        )

    monkeypatch.setattr(handoff, "choose", choose_terminal)
    monkeypatch.setattr(
        handoff, "launch", lambda _command, terminal: launches.append(terminal)
    )
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _visible_button(window, "Connect").click()
    with qtbot.waitSignal(window.actions.handoff_finished, timeout=_TIMEOUT):
        _visible_button(window, "Run in terminal").click()
    assert choices == (
        [("custom", custom, platform)]
        if platform == "linux"
        else [("iTerm2", "", platform)]
    )
    assert len(launches) == 1 and launches[0].prefix == expected_prefix


@pytest.mark.parametrize(
    ("draft", "inactive"), [("", ""), ("   ", "   "), ('terminal "unclosed', "")]
)
def test_bad_custom_draft_does_not_apply(draft, inactive, launch, qtbot, monkeypatch):
    monkeypatch.setattr(settings, "sys", SimpleNamespace(platform="linux"))
    window, _, _ = launch(recorded_call("status-campus-up"))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    dialog = _open_dialog(window)
    terminal = dialog.findChild(QComboBox)
    terminal.setCurrentIndex(terminal.findData("custom"))
    prefix = dialog.findChild(
        QLineEdit, options=Qt.FindChildOption.FindDirectChildrenOnly
    )
    prefix.setText(draft)
    _apply(dialog)
    assert window.settings == Settings()
    assert not Path(QSettings().fileName()).exists()
    assert any(
        label.isVisible() and "matching quotes" in label.text()
        for label in dialog.findChildren(QLabel)
    )

    terminal.setCurrentIndex(terminal.findData("xterm"))
    _apply(dialog)
    assert window.settings == Settings(linux_terminal="xterm", linux_custom=inactive)
    assert read_settings() == window.settings
    dialog.reject()


def test_desktop_session_creates_only_settings_file(launch, qtbot, tmp_path):
    action = recorded_call("tunnel-office-down-no-input", repeat=True)
    window, log, before = launch(
        recorded_call("status-campus-two-holders", repeat=True), action
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    dialog = _open_dialog(window)
    dialog.findChild(QSpinBox).setValue(45)
    _apply(dialog)
    dialog.reject()
    office = window.findChild(QWidget, "row:tunnel:campus:office")
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _visible_button(office, "Disconnect").click()
        confirm_disconnect(qtbot, window)
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        window.close()
    calls = [entry["argv"] for entry in log() if "argv" in entry]
    assert calls[:3] == [
        ["config", "path", "--json"],
        ["status", "--json"],
        action["argv"],
    ]
    after = {path for path in tmp_path.rglob("*") if path.is_file()}
    # On Linux, Qt can populate the Fontconfig cache on first use.
    fontconfig = Path(os.environ["XDG_CACHE_HOME"]) / "fontconfig"
    font_cache = {
        path
        for path in after
        if sys.platform == "linux"
        and path.parent == fontconfig
        and re.fullmatch(r"CACHEDIR\.TAG|[0-9a-f]{32}-le64\.cache-9", path.name)
    }
    assert after - before - font_cache == {Path(QSettings().fileName())}
    assert set(QSettings().allKeys()) == _KEYS
