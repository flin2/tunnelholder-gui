"""User settings shared by the desktop and the headless setup check."""

import re
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QSettings, Qt

from .. import handoff

if TYPE_CHECKING:
    from .main import DesktopWindow

_MIN_INTERVAL = 10
_MAX_INTERVAL = 3600
_LINUX_TERMINALS = (
    "auto",
    "x-terminal-emulator",
    "gnome-terminal",
    "ptyxis",
    "konsole",
    "xfce4-terminal",
    "xterm",
    "custom",
)
_MACOS_TERMINALS = ("Terminal", "iTerm2")


@dataclass(frozen=True)
class Settings:
    poll_interval: int = 30
    notifications_enabled: bool = True
    linux_terminal: str = "auto"
    linux_custom: str = ""
    macos_terminal: str = "Terminal"
    show_in_dock: bool = False

    def choose_terminal(self) -> handoff.Terminal | None:
        """Resolve the current platform's preference with the handoff rules."""
        if sys.platform == "darwin":
            return handoff.choose(self.macos_terminal, platform=sys.platform)
        return handoff.choose(self.linux_terminal, self.linux_custom, sys.platform)


def configure_settings_names() -> None:
    """Set the QSettings identity, including in a process without QApplication."""
    QCoreApplication.setOrganizationName("tunnelholder")
    QCoreApplication.setApplicationName("tunnelholder-gui")


def _parse_interval(value: object) -> int:
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{1,3}", value):
        value = int(value)
    if type(value) is int and _MIN_INTERVAL <= value <= _MAX_INTERVAL:
        return value
    raise ValueError


def _parse_enabled(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value in ("true", "false"):
        return value == "true"
    raise ValueError


def _parse_terminal(value: object, choices: tuple[str, ...]) -> str:
    if isinstance(value, str) and value in choices:
        return value
    raise ValueError


def _parse_custom(value: object) -> str:
    if isinstance(value, str) and "\x00" not in value:
        parts = shlex.split(value)
        if not parts or parts[0]:
            return value
    raise ValueError


def read_settings(log: Callable[[str], None] | None = None) -> Settings:
    """Read settings after configure_settings_names has run."""
    store = QSettings()
    defaults = Settings()

    def read(key, default, parse):
        # QSettings' file formats can return serialized numbers and booleans as text.
        try:
            return parse(store.value(key, default))
        except ValueError:
            if log is not None:
                log(f"Invalid setting {key}. Using the default.")
            return default

    return Settings(
        poll_interval=read("poll/interval", defaults.poll_interval, _parse_interval),
        notifications_enabled=read(
            "notifications/enabled", defaults.notifications_enabled, _parse_enabled
        ),
        show_in_dock=read("macos/show_in_dock", defaults.show_in_dock, _parse_enabled),
        linux_terminal=read(
            "terminal/linux",
            defaults.linux_terminal,
            lambda value: _parse_terminal(value, _LINUX_TERMINALS),
        ),
        linux_custom=read(
            "terminal/linux_custom", defaults.linux_custom, _parse_custom
        ),
        macos_terminal=read(
            "terminal/macos",
            defaults.macos_terminal,
            lambda value: _parse_terminal(value, _MACOS_TERMINALS),
        ),
    )


def write_settings(settings: Settings) -> bool:
    """Persist the settings and return whether QSettings saved them."""
    store = QSettings()
    store.setValue("poll/interval", settings.poll_interval)
    store.setValue("notifications/enabled", settings.notifications_enabled)
    store.setValue("terminal/linux", settings.linux_terminal)
    store.setValue("terminal/linux_custom", settings.linux_custom)
    store.setValue("terminal/macos", settings.macos_terminal)
    store.setValue("macos/show_in_dock", settings.show_in_dock)
    store.sync()
    return store.status() == QSettings.Status.NoError


def open_settings(window: "DesktopWindow") -> None:
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFormLayout,
        QLabel,
        QLineEdit,
        QSpinBox,
    )

    previous = window.findChild(QDialog, "settingsDialog")
    if previous is not None and previous.isVisible():
        previous.raise_()
        previous.activateWindow()
        return

    dialog = QDialog(window)
    dialog.setObjectName("settingsDialog")
    dialog.setWindowTitle("Settings")
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

    current = window.settings
    form = QFormLayout(dialog)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    interval = QSpinBox(dialog)
    interval.setRange(_MIN_INTERVAL, _MAX_INTERVAL)
    interval.setSuffix(" s")
    interval.setValue(current.poll_interval)
    form.addRow("&Poll interval", interval)
    notifications = QCheckBox("Enable &notifications", dialog)
    notifications.setChecked(current.notifications_enabled)
    form.addRow(notifications)

    platform = sys.platform
    terminal = None
    prefix = None
    dock = None
    if platform == "linux":
        terminal = QComboBox(dialog)
        labels = {"auto": "Automatic", "custom": "Custom"}
        for name in _LINUX_TERMINALS:
            terminal.addItem(labels.get(name, name), name)
        terminal.setCurrentIndex(terminal.findData(current.linux_terminal))
        form.addRow("&Terminal", terminal)
        prefix = QLineEdit(dialog)
        prefix.setText(current.linux_custom)
        prefix.setMinimumWidth(prefix.fontMetrics().horizontalAdvance("M") * 20)
        form.addRow("Command &prefix", prefix)
    elif platform == "darwin":
        if window.tray is not None:
            dock = QCheckBox("Show in &Dock", dialog)
            dock.setObjectName("showInDock")
            dock.setChecked(current.show_in_dock)
            form.addRow(dock)
            hint = QLabel(
                "Closing the window hides the Dock icon. Reopen from the menu bar.",
                dialog,
            )
            hint.setWordWrap(True)
            form.addRow(hint)
        terminal = QComboBox(dialog)
        terminal.addItems(_MACOS_TERMINALS)
        terminal.setCurrentText(current.macos_terminal)
        form.addRow("&Terminal", terminal)

    status = QLabel(dialog)
    status.setWordWrap(True)
    status.hide()
    form.addRow(status)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Close,
        parent=dialog,
    )
    form.addRow(buttons)
    apply = buttons.button(QDialogButtonBox.StandardButton.Apply)
    apply.setDefault(True)
    buttons.rejected.connect(dialog.reject)

    def apply_changes() -> None:
        updated = replace(
            window.settings,
            poll_interval=interval.value(),
            notifications_enabled=notifications.isChecked(),
        )
        if prefix is not None:
            choice = terminal.currentData()
            try:
                custom = _parse_custom(prefix.text())
                if choice == "custom" and not custom.strip():
                    raise ValueError
            except ValueError:
                if choice == "custom":
                    status.setText("Enter an executable name and use matching quotes.")
                    status.show()
                    prefix.setFocus()
                    return
                custom = updated.linux_custom
                prefix.setText(custom)
            updated = replace(updated, linux_terminal=choice, linux_custom=custom)
        elif terminal is not None:
            updated = replace(updated, macos_terminal=terminal.currentText())

        if dock is not None:
            updated = replace(updated, show_in_dock=dock.isChecked())

        if window.apply_settings(updated):
            status.hide()
        else:
            status.setText("Settings applied for this session. Saving failed.")
            status.show()

    if prefix is not None:

        def update_custom() -> None:
            prefix.setEnabled(terminal.currentData() == "custom")

        terminal.currentIndexChanged.connect(update_custom)
        update_custom()
    apply.clicked.connect(apply_changes)
    interval.setFocus()
    dialog.open()
