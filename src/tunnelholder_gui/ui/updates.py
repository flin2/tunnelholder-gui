"""On-demand PyPI version checks. Updates use the original tool manager."""

import json
import os
import shlex
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.tags import sys_tags
from packaging.utils import parse_sdist_filename, parse_wheel_filename
from packaging.version import Version
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, _upgrade
from ..contract import SUPPORTED_MINOR


def report_failure(parent: QWidget) -> None:
    reason = os.environ.pop(_upgrade.FAILURE, None)
    if not reason:
        return
    messages = {
        "installer": "The original installer could not be identified.",
        "install": "The package manager could not finish the upgrade.",
        "version": "The requested versions could not be verified.",
        "check": "The updated installation did not pass the setup check.",
    }
    QMessageBox.warning(
        parent,
        "Update incomplete",
        messages.get(reason, "The update did not finish.")
        + " Open Check for Updates and use Show Command to retry in a terminal.",
    )


def latest_release(data: bytes, package: str) -> Version:
    """Find a stable, non-yanked release for this Python and CLI series."""
    releases = set()
    compatible = frozenset(sys_tags())
    for file in json.loads(data)["files"]:
        if file.get("yanked", False) is not False:
            continue
        name = file["filename"]
        try:
            if name.endswith(".whl"):
                project, release, _, tags = parse_wheel_filename(name)
                if compatible.isdisjoint(tags):
                    continue
            else:
                project, release = parse_sdist_filename(name)
            supported = SpecifierSet(file.get("requires-python") or "")
        except ValueError:
            continue
        if (
            project != package
            or release.is_prerelease
            or not supported.contains(".".join(map(str, sys.version_info[:3])))
        ):
            continue
        if package == "tunnelholder" and release.release[:2] != SUPPORTED_MINOR:
            continue
        releases.add(release)
    return max(releases)


def _status(
    reply: QNetworkReply, package: str, installed: str | None, targets: dict[str, str]
) -> str:
    if reply.error() != QNetworkReply.NetworkError.NoError:
        return "Check failed. Check your connection and try again."
    try:
        latest = latest_release(bytes(reply.readAll()), package)
        if installed is None:
            return f"Available on PyPI · {latest}"
        if latest > Version(installed):
            targets[package] = str(latest)
            return f"Update available · {latest}"
        return "Up to date"
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return "Could not determine the latest compatible release."


class UpdateDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Check for Updates")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.network = QNetworkAccessManager(self)
        self.manager = _upgrade.installer(Path(sys.prefix))
        self.targets: dict[str, str] = {}
        self.pending = 2
        body = QVBoxLayout(self)
        body.setSpacing(12)
        try:
            cli = version("tunnelholder")
        except PackageNotFoundError:
            cli = None
        for name, package, installed in (
            ("TunnelHolder GUI", "tunnelholder-gui", __version__),
            ("Bundled CLI", "tunnelholder", cli),
        ):
            row = QHBoxLayout()
            row.addWidget(QLabel(f"{name} · {installed or 'Not installed'}"))
            row.addStretch()
            status = QLabel("Checking PyPI...")
            row.addWidget(status)
            body.addLayout(row)
            self._check(package, installed, status)
        self.note = QLabel()
        self.note.setWordWrap(True)
        body.addWidget(self.note)
        self.details = QWidget()
        line = QHBoxLayout(self.details)
        line.setContentsMargins(0, 0, 0, 0)
        manager = QComboBox()
        manager.addItems(list(_upgrade.COMMANDS))
        if self.manager:
            manager.setCurrentText(self.manager)
            manager.setEnabled(False)
        command = QLineEdit()
        command.setReadOnly(True)

        def show_command(tool: str) -> None:
            command.setText(shlex.join(_upgrade.command(tool, Path(sys.prefix))))
            command.setCursorPosition(0)

        manager.currentTextChanged.connect(show_command)
        show_command(manager.currentText())
        copy = QPushButton("Copy command")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(command.text()))
        for widget in (manager, command, copy):
            line.addWidget(widget)
        body.addWidget(self.details)
        self.details.hide()
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        controls.rejected.connect(self.reject)
        toggle = controls.addButton(
            "Show Command", QDialogButtonBox.ButtonRole.ActionRole
        )
        toggle.setCheckable(True)
        toggle.toggled.connect(self.details.setVisible)
        toggle.toggled.connect(
            lambda shown: toggle.setText("Hide Command" if shown else "Show Command")
        )
        self.restart = controls.addButton(
            "Update and Restart", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.restart.setAutoDefault(False)
        self.restart.clicked.connect(self._restart)
        body.addWidget(controls)
        self._refresh()
        self.resize(550, self.sizeHint().height())

    def _refresh(self) -> None:
        self.restart.setEnabled(False)
        if not self.manager or not _upgrade.executable(self.manager):
            self.note.setText(
                "Automatic updates need a standard uv or pipx installation. "
                "Use Show Command for manual updates."
            )
        elif self.pending:
            self.note.setText("Checking for available updates…")
        elif self.targets:
            self.note.setText(
                f"TunnelHolder will quit, update with {self.manager}, and reopen. "
                "Remote holders are unchanged."
            )
            self.restart.setEnabled(True)
        else:
            self.note.setText("Use Show Command to view the manual upgrade command.")

    def _restart(self) -> None:
        window = self.parentWidget()
        if not self.targets or self.pending or not self.manager or window._quitting:
            return
        if window._busy or window.runner.action_running or window._quit_prompt:
            self.note.setText("An action is in progress. Try again when it finishes.")
            return
        current = _upgrade.installer(Path(sys.prefix))
        if current != self.manager or not _upgrade.executable(self.manager):
            self.note.setText(
                "The installer is unavailable. Use Show Command to update manually."
            )
            return
        try:
            helper = _upgrade.start(self.manager, self.targets)
        except OSError:
            self.note.setText(
                "Could not start the updater. Use Show Command to update manually."
            )
            return

        def approve() -> None:
            try:
                helper.stdin.write(b"1")
                helper.stdin.close()
            except BrokenPipeError:
                _upgrade._report_failure()

        window.quit_finished.connect(approve)
        self.accept()
        window.request_quit()

    def _check(self, package: str, installed: str | None, status: QLabel) -> None:
        request = QNetworkRequest(QUrl(f"https://pypi.org/simple/{package}/"))
        request.setRawHeader(b"Accept", b"application/vnd.pypi.simple.v1+json")
        reply = self.network.get(request)
        QTimer.singleShot(15000, reply, reply.abort)

        def finished():
            status.setText(_status(reply, package, installed, self.targets))
            self.pending -= 1
            self._refresh()
            reply.deleteLater()

        reply.finished.connect(finished)


def open_updates(parent: QWidget) -> None:
    dialog = parent.findChild(UpdateDialog)
    if dialog is None:
        dialog = UpdateDialog(parent)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
