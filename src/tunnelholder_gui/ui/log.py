"""In-memory activity log and shared command observation."""

import re
import shlex
from collections.abc import Callable

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices,
    QFont,
    QFontDatabase,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..commands import Invocation
from ..runner import Run, Runner

_URL = re.compile(r"""(?<![\w+./:-])https?://[^\s<>"']+""", re.IGNORECASE)


def _web_url(url: QUrl) -> bool:
    return (
        url.isValid() and url.scheme().lower() in {"http", "https"} and bool(url.host())
    )


class ActivityLog(QWidget):
    """Display command headers and standard error as literal text."""

    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("activityLog")
        self._has_lines = False
        self._command_id: int | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 10)
        layout.setSpacing(5)
        header = QHBoxLayout()
        title = QLabel("Activity log", self)
        title.setObjectName("logTitle")
        close = QPushButton("× Close", self)
        close.setAccessibleName("Close activity log")
        close.clicked.connect(self.close_requested.emit)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(close)
        layout.addLayout(header)

        self.view = QTextBrowser(self)
        self.view.setAccessibleName("Activity log")
        self.view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.view.setOpenLinks(False)
        self.view.setOpenExternalLinks(False)
        self.view.anchorClicked.connect(self._open_link)
        self.view.document().setMaximumBlockCount(5000)
        self.view.setMinimumHeight(45)
        layout.addWidget(self.view)

    def append(self, text: str, *, heading: bool = False) -> None:
        scroll = self.view.verticalScrollBar()
        at_end = scroll.value() == scroll.maximum()
        cursor = QTextCursor(self.view.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self._has_lines:
            cursor.insertBlock()
        self._has_lines = True

        plain = QTextCharFormat()
        if heading:
            plain.setFontWeight(QFont.Weight.DemiBold)
            cursor.insertText(text, plain)
        else:
            self._insert_line(cursor, text, plain)
        if at_end:
            scroll.setValue(scroll.maximum())

    def _insert_line(
        self, cursor: QTextCursor, text: str, plain: QTextCharFormat
    ) -> None:
        offset = 0
        for match in _URL.finditer(text):
            url_text = match[0].rstrip(".,!?")
            for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
                if url_text.endswith(closing) and url_text.count(
                    closing
                ) > url_text.count(opening):
                    url_text = url_text[:-1]
            if not _web_url(QUrl(url_text)):
                continue
            cursor.insertText(text[offset : match.start()], plain)
            link = QTextCharFormat()
            link.setAnchor(True)
            link.setAnchorHref(url_text)
            link.setFontUnderline(True)
            cursor.insertText(url_text, link)
            offset = match.start() + len(url_text)
        cursor.insertText(text[offset:], plain)

    @staticmethod
    def _open_link(url: QUrl) -> None:
        if _web_url(url):
            QDesktopServices.openUrl(url)

    def command_header(self, run_id: int, invocation: Invocation) -> None:
        assert invocation.gui_argv is not None
        self._command_id = run_id
        self.append(f"$ th {shlex.join(invocation.gui_argv)}", heading=True)

    def command_line(self, run_id: int, invocation: Invocation, line: str) -> None:
        if self._command_id != run_id:
            self.command_header(run_id, invocation)
        self.append(line)


class LoggedRunner:
    """Keep all callers, including polling and diagnostics, on the same log."""

    def __init__(
        self,
        runner: Runner,
        log: ActivityLog,
        check_config: Callable[[], None] | None = None,
    ) -> None:
        self._check_config = check_config
        self._runner = runner
        self._log = log
        self._next_id = 0
        self._actions: set[Run] = set()

    @property
    def action_running(self) -> bool:
        return bool(self._actions)

    def start(self, invocation: Invocation) -> Run:
        # Queue ahead of Runner's deferred start so a save can cancel a pending action.
        named_check = invocation.name == "check" and any(
            not arg.startswith("-") for arg in invocation.terminal_argv[1:]
        )
        if self._check_config is not None and (not invocation.read_only or named_check):
            QTimer.singleShot(0, self._log, self._check_config)
        run = self._runner.start(invocation)
        self._next_id += 1
        run_id = self._next_id
        self._log.command_header(run_id, invocation)
        run.stderr_line.connect(
            lambda line: self._log.command_line(run_id, invocation, line)
        )
        if not invocation.read_only:
            self._actions.add(run)
            run.finished.connect(lambda _result: self._actions.discard(run))
        return run

    def shutdown(self, grace: float = 30.0) -> bool:
        return self._runner.shutdown(grace=grace)
