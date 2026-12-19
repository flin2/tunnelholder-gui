"""Run and display TunnelHolder diagnostics."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, Qt, QTimer, Slot
from PySide6.QtGui import QFont, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import commands
from ..contract import Envelope
from ..diagnose import Problem, doctor_rows, pair_check
from ..runner import Result, Run

if TYPE_CHECKING:
    from .window import Window

_TOP = Qt.AlignmentFlag.AlignTop
_RIGHT = Qt.AlignmentFlag.AlignRight
_CHECK_STATES = {"ok": "Passed", "fail": "Failed", "skipped": "Skipped"}


def _label(text: str, *, bold: bool = False, wrap: bool = False) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    if bold:
        font = label.font()
        font.setWeight(QFont.Weight.DemiBold)
        label.setFont(font)
    if wrap:
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    return button


def _set_status(label: QLabel, text: str, state: str) -> None:
    label.setText(text)
    label.setProperty("diagnoseState", state)
    label.style().unpolish(label)
    label.style().polish(label)


def _copy_line(text: str, description: str, *, prefix: str = "") -> QHBoxLayout:
    line = QHBoxLayout()
    copy = _button("Copy")
    copy.setAccessibleName(description)
    copy.clicked.connect(lambda: QApplication.clipboard().setText(text))
    line.addWidget(_label(prefix + text, wrap=True), 1, _TOP)
    line.addWidget(copy, 0, _TOP)
    return line


def _group(title: str, results: QVBoxLayout) -> QVBoxLayout:
    box = QGroupBox()
    box.setAccessibleName(title)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(10, 7, 10, 7)
    layout.setSpacing(5)
    layout.addWidget(_label(title, bold=True, wrap=True))
    results.addWidget(box)
    return layout


def _show_problems(results: QVBoxLayout, problems: list[Problem]) -> None:
    if problems:
        group = _group("Problems", results)
        for problem in problems:
            group.addWidget(_label(problem["message"], wrap=True))
            if problem["fix"]:
                group.addLayout(
                    _copy_line(problem["fix"], "Copy fix for " + problem["message"])
                )


def _show_check(results: QVBoxLayout, envelope: Envelope) -> None:
    pairs = pair_check(envelope)
    if not pairs:
        results.addWidget(_label("No check rows reported."))

    current_group = None
    paired = 0
    for row, problem in pairs:
        if row["group"] != current_group:
            current_group = row["group"]
            group = _group(current_group.capitalize(), results)

        header = QHBoxLayout()
        header.addWidget(_label(row["subject"], bold=True, wrap=True), 1)
        state = _label("", bold=True)
        _set_status(state, _CHECK_STATES[row["result"]], row["result"])
        header.addWidget(state, 0, _TOP)
        group.addLayout(header)
        group.addWidget(_label(row["detail"], wrap=True))
        if problem is not None:
            paired += 1
            if problem["message"] != row["detail"]:
                group.addWidget(_label(problem["message"], wrap=True))
            if problem["fix"]:
                group.addLayout(
                    _copy_line(
                        problem["fix"], f"Copy {current_group} fix for {row['subject']}"
                    )
                )

    _show_problems(results, envelope["problems"][paired:])


def _show_doctor(results: QVBoxLayout, envelope: Envelope) -> None:
    places = doctor_rows(envelope)
    if not places:
        results.addWidget(_label("No doctor places reported."))

    # Doctor lists the client first. A holder may also be named "client".
    for position, place in enumerate(places):
        title = "Client" if position == 0 else f"Holder {place.where}"
        target = place.where
        if position > 0 and target == "client":
            target = "holder client"
        if place.system:
            title += f" • {place.system}"
        group = _group(title, results)

        if place.programs:
            table = QGridLayout()
            table.setHorizontalSpacing(16)
            table.setVerticalSpacing(5)
            table.setColumnStretch(0, 3)
            table.setColumnStretch(2, 1)
            table.setColumnStretch(3, 1)
            for column, name in enumerate(("Program", "Found", "Version", "Minimum")):
                table.addWidget(_label(name, bold=True), 0, column)
            index = 1
            for program in place.programs:
                table.addWidget(_label(program.name, wrap=True), index, 0, _TOP)
                found = _label("Yes" if program.found else "No")
                _set_status(found, found.text(), "fail" if program.failing else "ok")
                table.addWidget(found, index, 1, _TOP)
                table.addWidget(
                    _label(program.version or "—", wrap=True), index, 2, _TOP
                )
                table.addWidget(
                    _label(program.minimum or "—", wrap=True), index, 3, _TOP
                )
                index += 1
                if program.failing and program.found:
                    table.addWidget(
                        _label("Version requirement not met."), index, 0, 1, 4
                    )
                    index += 1
                if program.known_good:
                    detail = _label(f"Known good: {program.known_good}", wrap=True)
                    table.addWidget(detail, index, 0, 1, 4)
                    index += 1
                if program.failing and program.install:
                    advice = _copy_line(
                        program.install,
                        f"Copy install advice for {program.name} on {target}",
                        prefix=f"On {target}: ",
                    )
                    table.addLayout(advice, index, 0, 1, 4)
                    index += 1
            group.addLayout(table)
        else:
            group.addWidget(_label("No programs reported."))

        if place.namespace is not None:
            available = place.namespace["available"]
            state = _label("", bold=True)
            _set_status(
                state,
                "Namespace available" if available else "Namespace unavailable",
                "ok" if available else "fail",
            )
            group.addWidget(state)
            for detail in (place.namespace["reason"], place.namespace["detail"]):
                if detail:
                    group.addWidget(_label(detail, wrap=True))

    _show_problems(results, envelope["problems"])


class _DiagnoseDialog(QDialog):
    def __init__(self, window: "Window") -> None:
        super().__init__(window)
        self.setObjectName("diagnoseDialog")
        self.setWindowTitle("Diagnose")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(620, 540)
        self.setMinimumSize(400, 280)
        self._closing = False
        self._window = window
        self._run: Run | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        controls = QHBoxLayout()
        self._skip_logins = QCheckBox("Skip &logins")
        self._run_button = _button("Run checks")
        self._run_button.clicked.connect(self._run_checks)
        controls.addWidget(self._skip_logins)
        controls.addStretch()
        controls.addWidget(self._run_button)
        layout.addLayout(controls)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._scroll.setAccessibleName("Diagnostic results")
        layout.addWidget(self._scroll, 1)

        close = _button("Close")
        close.clicked.connect(self.reject)
        layout.addWidget(close, 0, _RIGHT)

        self._set_reports("Ready", "Ready")
        window.actions.targets_changed.connect(self._sync_availability)
        window._diagnose_menu.enabledChanged.connect(self._sync_availability)
        self._sync_availability()
        self._apply_palette()
        self._run_button.setFocus()

    def _apply_palette(self) -> None:
        dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        passed = "#69d8a7" if dark else "#007954"
        failed = "#f4bb70" if dark else "#9b5200"
        stylesheet = f"""
            QLabel[diagnoseState="ok"] {{ color: {passed}; }}
            QLabel[diagnoseState="fail"] {{ color: {failed}; }}
        """
        if self.styleSheet() != stylesheet:
            self.setStyleSheet(stylesheet)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._apply_palette()

    def _set_reports(self, check: str, doctor: str) -> None:
        contents = QWidget()
        contents.setBackgroundRole(QPalette.ColorRole.Base)
        contents.setAutoFillBackground(True)
        reports = QVBoxLayout(contents)
        reports.setContentsMargins(10, 10, 10, 10)
        reports.setSpacing(12)
        sections = []
        for title, text in (("Check", check), ("Doctor", doctor)):
            section = QGroupBox(title)
            body = QVBoxLayout(section)
            body.setSpacing(7)
            status = _label(text, bold=True)
            body.addWidget(status)
            reports.addWidget(section)
            sections.append((body, status))
        (self._check, self._check_status), (self._doctor, self._doctor_status) = (
            sections
        )
        reports.addStretch()
        self._scroll.setWidget(contents)

    @Slot()
    def _sync_availability(self) -> None:
        if self._closing:
            return
        window = self._window
        # Only a save requires a fresh status. Diagnostics also work without a config.
        waiting = window.poller.generation > 0 and not window.actions.targets_valid()
        blocked = window._blocked or window._quitting
        if waiting or blocked:
            if self._run is not None:
                self._run.cancel()
                self._run = None
            status = "Unavailable" if blocked else "Waiting for fresh status…"
        elif self._run is not None or self._run_button.isEnabled():
            return
        else:
            status = "Ready"
        self._set_reports(status, status)
        self._run_button.setEnabled(not waiting and not blocked)
        self._skip_logins.setEnabled(True)

    def _start(self, command: commands.Invocation) -> Run:
        # Check for saves again just before the runner's deferred process start.
        QTimer.singleShot(0, self, self._window._watch_changed)
        return self._window.runner.start(command)

    @Slot()
    def _run_checks(self) -> None:
        self._window._watch_changed()
        if self._closing or not self._run_button.isEnabled():
            return
        self._set_reports("Running…", "Waiting for Check…")
        self._run_button.setEnabled(False)
        self._skip_logins.setEnabled(False)
        self._run = self._start(commands.check(no_login=self._skip_logins.isChecked()))
        self._run.finished.connect(self._check_finished)

    @staticmethod
    def _show_outcome(results: QVBoxLayout, status: QLabel, result: Result) -> None:
        if result.envelope is None:
            _set_status(status, "Unavailable", "fail")
            for line in (result.message, *result.stderr):
                if line:
                    results.addWidget(_label(line, wrap=True))
        elif result.ok:
            _set_status(status, "Completed", "ok")
        else:
            _set_status(status, "Failed", "fail")
            if not result.envelope["problems"]:
                results.addWidget(_label(result.message, wrap=True))

    @Slot(object)
    def _check_finished(self, result: Result) -> None:
        self._window._watch_changed()
        if self.sender() is not self._run:
            return
        self._show_outcome(self._check, self._check_status, result)
        if result.envelope is not None:
            _show_check(self._check, result.envelope)
        if result.failure == "cancelled":
            self._doctor_status.setText("Cancelled")
            self._finish()
            return
        self._doctor_status.setText("Running…")
        self._run = self._start(commands.doctor())
        self._run.finished.connect(self._doctor_finished)

    @Slot(object)
    def _doctor_finished(self, result: Result) -> None:
        self._window._watch_changed()
        if self.sender() is not self._run:
            return
        self._show_outcome(self._doctor, self._doctor_status, result)
        if result.envelope is not None:
            _show_doctor(self._doctor, result.envelope)
        self._finish()

    def _finish(self) -> None:
        self._run = None
        self._run_button.setEnabled(True)
        self._skip_logins.setEnabled(True)

    def done(self, result: int) -> None:
        self._closing = True
        if self._run is not None:
            self._run.cancel()
            self._run = None
        super().done(result)


def open_diagnose(window: "Window") -> None:
    """Show one diagnostic dialog for this window."""
    dialog = next(
        (
            child
            for child in window.findChildren(
                _DiagnoseDialog, options=Qt.FindChildOption.FindDirectChildrenOnly
            )
            if not child._closing
        ),
        None,
    )
    if dialog is None:
        dialog = _DiagnoseDialog(window)
    if dialog.isMinimized():
        dialog.showNormal()
    else:
        dialog.show()
    dialog.raise_()
    dialog.activateWindow()
