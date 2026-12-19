"""The TunnelHolder window, its first launch, and configuration watching."""

import errno
import os
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path

from PySide6.QtCore import (
    QDateTime,
    QEvent,
    QFileSystemWatcher,
    QLocale,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import commands, handoff
from ..actions import Actions, Button, RowControls, buttons
from ..commands import Invocation
from ..diagnose import holder_reason
from ..model import Holder, Key, Route, RowKey, Snapshot, Tunnel
from ..poller import Poller
from ..runner import Result, Runner
from . import diagnose, settings, updates
from .controls import (
    ConfigLink,
    InfoButton,
    LayoutSwitch,
    Popover,
    _accent,
    _blend,
    _dark,
    _pen,
    draw_state_mark,
)
from .log import ActivityLog, LoggedRunner

_RIGHT = Qt.AlignmentFlag.AlignRight
_TOP = Qt.AlignmentFlag.AlignTop
_MIDDLE = Qt.AlignmentFlag.AlignVCenter
_CLICK = Qt.FocusPolicy.ClickFocus
_PLAIN = Qt.TextFormat.PlainText
_PAGES = {
    "tunnel": "Tunnels",
    "holder": "Holders",
    "route": "Connections",
    "key": "Keys",
}
_KINDS = {
    "anyconnect": "AnyConnect",
    "globalprotect": "GlobalProtect",
    "tailscale": "Tailscale",
    "lima": "Lima",
    "ssh": "SSH",
    "local": "Local",
}
_COMPATIBILITY_ERRORS = {"version-unsupported", "not-installed"}
_PENDING_SAFE = {"why", "ssh", "copy-alias"}
_CONFIRM_OPERATIONS = {"tunnel": "down", "route": "close", "holder": "update"}
_NAME_WIDTH = 174
_CANCEL = Button("cancel", "Cancel")
_RowData = Tunnel | Holder | Route | Key


def _name(key: RowKey) -> str:
    return f"{key[1]} on {key[2]}" if key[0] == "tunnel" else key[1]


def _tooltip(text: str) -> str:
    # Qt interprets some tooltip strings as HTML, so escape all supplied text.
    return '<qt style="white-space:pre-wrap">' + escape(text) + "</qt>"


def _copy(text: str) -> None:
    QApplication.clipboard().setText(text)


def _push(text: str, parent: QWidget) -> QPushButton:
    button = QPushButton(text, parent)
    button.setAutoDefault(False)
    return button


def _label(text: str = "", *, wrap: bool = False) -> QLabel:
    label = QLabel()
    label.setTextFormat(_PLAIN)
    label.setText(text)
    label.setWordWrap(wrap)
    return label


class _ElidedLabel(QLabel):
    def __init__(
        self, *, fit: bool = False, mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight
    ) -> None:
        super().__init__()
        self.setTextFormat(_PLAIN)
        self.setSizePolicy(
            QSizePolicy.Policy.Maximum if fit else QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self._full = ""
        self._mode = mode

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        hint.setWidth(self.fontMetrics().horizontalAdvance(self._full) + 5)
        return hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint

    def set_value(self, text: str, detail: str | None = None) -> None:
        if text != self._full:
            self._full = text
            self.updateGeometry()
        self.setAccessibleName(text)
        self.setToolTip(_tooltip(detail or text) if text else "")
        self._elide()

    def _elide(self) -> None:
        self.setText(
            self.fontMetrics().elidedText(
                self._full, self._mode, self.contentsRect().width()
            )
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._elide()
            self.updateGeometry()


def _nav_icon(page: str, color: QColor) -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.scale(2, 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(_pen(color, 1.45))
        if page == "tunnel":
            painter.drawLine(QPointF(6, 5), QPointF(10, 5))
            painter.drawLine(QPointF(10, 5), QPointF(10, 10))
            painter.drawEllipse(QRectF(2, 3, 4, 4))
            painter.drawEllipse(QRectF(8, 10, 4, 4))
        elif page == "holder":
            painter.drawRoundedRect(QRectF(2, 2, 12, 5), 1.5, 1.5)
            painter.drawRoundedRect(QRectF(2, 9, 12, 5), 1.5, 1.5)
        elif page == "route":
            painter.drawLine(QPointF(3, 4), QPointF(7, 8))
            painter.drawLine(QPointF(7, 8), QPointF(3, 12))
            painter.drawLine(QPointF(8.5, 12), QPointF(13.5, 12))
        else:
            painter.drawEllipse(QRectF(7.5, 2, 6, 6))
            painter.drawLine(QPointF(8.5, 7), QPointF(2.5, 13))
            painter.drawLine(QPointF(4, 11.5), QPointF(2.5, 10))
            painter.drawLine(QPointF(5.5, 10), QPointF(7, 11.5))
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


class _StateMark(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("stateIcon")
        self.setFixedSize(16, 16)
        self.state = ""

    def paintEvent(self, _event) -> None:
        with QPainter(self) as painter:
            draw_state_mark(painter, self.state, self.palette())


@dataclass(frozen=True)
class _Offer:
    button_id: str
    generation: int
    invocation: Invocation


@dataclass
class _ConnectionPrompt:
    dialog: QMessageBox
    generation: int
    operation: str
    target: Tunnel | Route | Holder
    holder: Holder | None
    offer: _Offer | None
    version: str | None = None


@dataclass(frozen=True)
class _Notice:
    title: str
    lines: tuple[tuple[str, str | None], ...] = ()
    offer: _Offer | None = None
    error: bool = True


class _ActionFailure(_Notice):
    """A failed row action that expires on the next user action."""


class _TargetNotice(_Notice):
    """Advice that applies only to the current configuration."""


@dataclass(frozen=True, kw_only=True)
class _HolderVerification(_TargetNotice):
    holder: Holder | None


class _TerminalFailure(_TargetNotice):
    """A failed terminal launch that can be retried on the row."""


class _PollFailure(_Notice):
    """The latest poll produced no fresh observation."""


def _historical_failure(notice: _ActionFailure) -> _ActionFailure:
    return _ActionFailure(
        "Action from the previous configuration failed",
        tuple((message, None) for message, _fix in notice.lines),
    )


def _problems(problems: list[dict]) -> tuple[tuple[str, str | None], ...]:
    return tuple((problem["message"], problem["fix"]) for problem in problems)


def _result_lines(result: Result) -> tuple[tuple[str, str | None], ...]:
    if result.envelope and result.envelope["problems"]:
        return _problems(result.envelope["problems"])
    return tuple((line, None) for line in (result.message, *result.stderr) if line)


class _NoticePanel(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("notice")
        self._notice: _Notice | None = None
        self._action_button: QPushButton | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(10, 5, 10, 5)
        self._layout.setSpacing(3)
        self.hide()

    def show_notice(
        self,
        notice: _Notice | None,
        *,
        action: tuple[str, Callable[[], None]] | None = None,
        dismiss: Callable[[], None] | None = None,
    ) -> None:
        if notice is self._notice:
            return
        self._notice = notice
        self._action_button = None
        while self._layout.count():
            widget = self._layout.takeAt(0).widget()
            widget.setEnabled(False)
            widget.hide()
            widget.deleteLater()
        self.setVisible(notice is not None)
        if notice is None:
            return

        self.setProperty("error", notice.error)
        self.style().unpolish(self)
        self.style().polish(self)
        header = QWidget(self)
        top = QHBoxLayout(header)
        top.setContentsMargins(0, 0, 0, 0)
        label = _label(notice.title, wrap=True)
        label.setObjectName("noticeTitle")
        top.addWidget(label, 1)
        if action is not None:
            button = _push(action[0], header)
            button.clicked.connect(action[1])
            self._action_button = button
            top.addWidget(button)
        if dismiss is not None:
            button = _push("Dismiss", header)
            button.setAccessibleName("Dismiss " + notice.title)
            button.clicked.connect(dismiss)
            top.addWidget(button)
        self._layout.addWidget(header)
        header.show()

        for message, fix in notice.lines:
            if message:
                label = _label(message, wrap=True)
                label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                label.setToolTip(_tooltip(message))
                self._layout.addWidget(label)
                label.show()
            if fix is not None:
                line = QWidget(self)
                row = QHBoxLayout(line)
                row.setContentsMargins(0, 0, 0, 0)
                label = _label(fix, wrap=True)
                label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                label.setToolTip(_tooltip(fix))
                row.addWidget(label, 1)
                button = _push("Copy", line)
                button.clicked.connect(lambda _checked=False, text=fix: _copy(text))
                row.addWidget(button)
                self._layout.addWidget(line)
                line.show()

    def set_action_enabled(self, enabled: bool) -> None:
        if self._action_button is not None:
            self._action_button.setEnabled(enabled)


def _state(row: _RowData) -> str:
    if isinstance(row, Route):
        return row.connection
    if isinstance(row, Key):
        return "authorized" if row.authorized else "not authorized"
    return row.state


def _age(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _since(value: str, form: str = "HH:mm") -> str:
    moment = QDateTime.fromString(value, Qt.DateFormat.ISODate)
    return moment.toLocalTime().toString(form) if moment.isValid() else value


class _Row(QWidget):
    """Retain item identity and its unchanged buttons between updates."""

    def __init__(
        self,
        key: RowKey,
        trigger: Callable,
        select: Callable[[RowKey], None],
        toggle: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.key = key
        self._trigger = trigger
        self._select = select
        self.setObjectName(("group:" if toggle else "row:") + ":".join(key))
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setProperty("row", True)
        self.setProperty("group", toggle is not None)
        self.setFocusPolicy(_CLICK)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAccessibleName(_name(key))
        self._buttons: dict[str, QPushButton] = {}
        self._button_specs: tuple[Button, ...] = ()
        self._generation: int | None = None
        self._note_text = ""
        self._reflowed = False
        self._information = ""
        self._info_popup: Popover | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self._line = QWidget(self)
        self._grid = QGridLayout(self._line)
        self._grid.setContentsMargins(12, 3, 9, 3)
        self._grid.setHorizontalSpacing(7)
        self._grid.setVerticalSpacing(2)
        self._grid.setColumnMinimumWidth(0, _NAME_WIDTH)
        self._grid.setColumnStretch(1, 1)
        layout.addWidget(self._line)

        identity = QWidget(self._line)
        identity.setFixedWidth(_NAME_WIDTH)
        # Keep the name and status centered together when controls wrap.
        identity.setMinimumHeight(32)
        self._name_box = QHBoxLayout(identity)
        self._name_box.setContentsMargins(0, 0, 8, 0)
        self._name_box.setSpacing(3)
        self._toggle = None
        if toggle is not None:
            self._toggle = QToolButton(identity)
            self._toggle.setObjectName("groupToggle")
            self._toggle.setAutoRaise(True)
            self._toggle.setCheckable(True)
            self._toggle.clicked.connect(lambda: self._select(self.key))
            self._toggle.clicked.connect(lambda: toggle())
            self._name_box.addWidget(self._toggle)
        self._title = _ElidedLabel(fit=True)
        self._title.setObjectName("rowTitle")
        self._name_box.addWidget(self._title)
        self._holder_name = _ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self._holder_name.setObjectName("secondary")
        self._holder_name.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
        )
        self._holder_name.setMaximumWidth(75)
        self._name_box.addWidget(self._holder_name)
        self._name_box.addStretch()
        self._info = InfoButton(identity)
        self._info.setAccessibleName(f"Details for {_name(key)}")
        self._info.clicked.connect(self._show_information)
        self._name_box.addWidget(self._info)
        self._grid.addWidget(identity, 0, 0)

        self._status = QWidget(self._line)
        self._status.setMinimumHeight(identity.minimumHeight())
        state = QHBoxLayout(self._status)
        state.setContentsMargins(0, 0, 0, 0)
        state.setSpacing(6)
        self._mark = _StateMark()
        self._state = _label()
        self._state.setObjectName("state")
        self._when = _ElidedLabel()
        self._when.setObjectName("secondary")
        state.addWidget(self._mark, alignment=_MIDDLE)
        state.addWidget(self._state, alignment=_MIDDLE)
        state.addWidget(self._when, 1, alignment=_MIDDLE)
        self._grid.addWidget(self._status, 0, 1)

        self._control_box = QWidget(self._line)
        self._control_layout = QHBoxLayout(self._control_box)
        self._control_layout.setContentsMargins(0, 0, 0, 0)
        self._control_layout.setSpacing(6)
        self._note = _label()
        self._note.setObjectName("secondary")
        self._control_layout.addWidget(self._note)
        self._grid.addWidget(self._control_box, 0, 2, alignment=_RIGHT)

        self.notice = _NoticePanel()
        layout.addWidget(self.notice)

    def set_observation(
        self,
        row: _RowData,
        *,
        update_to: str | None = None,
        grouped: bool = False,
        expanded: bool = True,
    ) -> None:
        state = _state(row)
        details = []
        holder = ""
        when = ""
        raw_when = None
        if isinstance(row, Tunnel):
            details.append(f"Type: {_KINDS.get(row.kind, row.kind)}")
            details.append(f"Holder: {row.holder}")
            if not grouped:
                holder = row.holder
            if row.since:
                when, raw_when = _since(row.since), row.since
                local = _since(row.since, "yyyy-MM-dd HH:mm:ss t")
                details.append(f"Connected since: {local}")
        elif isinstance(row, Holder):
            if row.kind:
                details.append(f"Type: {_KINDS.get(row.kind, row.kind)}")
            if row.version:
                details.append(f"Version: {row.version}")
                if update_to:
                    details.append(f"Update available: {update_to}")
                    if row.state == "mismatch":
                        when = f"{row.version} → {update_to}"
            if self._toggle is not None:
                self._toggle.setChecked(expanded)
                arrow = Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
                self._toggle.setArrowType(arrow)
                self._toggle.setAccessibleName(
                    ("Collapse " if expanded else "Expand ") + row.name
                )
        elif isinstance(row, Route):
            if row.destination:
                details.append(f"Destination: {row.destination}")
            details.append(f"Via: {row.via}")
            if row.age is not None:
                when = _age(row.age)
        self._name_box.setContentsMargins(17 if grouped else 0, 0, 8, 0)
        self._title.set_value(self.key[1])
        self._set_holder_name(holder)
        self._set_information("\n".join(details))
        self._mark.state = state
        self._mark.update()
        self._state.setText(state.capitalize())
        self._when.set_value("· " + when if when else "", raw_when)

    def set_unobserved(self) -> None:
        self._name_box.setContentsMargins(0, 0, 8, 0)
        self._set_holder_name(self.key[2] if self.key[0] == "tunnel" else "")
        self._set_information("")
        self._mark.state = "unknown"
        self._mark.update()
        self._state.setText("No current status")
        self._when.set_value("")

    def _set_holder_name(self, holder: str) -> None:
        self._holder_name.set_value(f"· {holder}" if holder else "", holder)
        self._holder_name.setVisible(bool(holder))

    def _set_information(self, text: str) -> None:
        if text != self._information and self._info_popup is not None:
            self._info_popup.hide()
        self._information = text
        self._sync_information()

    def _sync_information(self) -> None:
        why = self._buttons.get("why")
        self._info.setVisible(bool(self._information) and why is None)
        self._info.setToolTip(_tooltip(self._information) if self._information else "")
        if why is not None:
            details = f"\n\n{self._information}" if self._information else ""
            why.setToolTip(_tooltip(why.accessibleName() + details))

    def _details(self) -> Popover:
        if self._info_popup is None:
            title = {"tunnel": "Tunnel", "holder": "Holder", "route": "Connection"}
            self._info_popup = Popover(
                self._info, f"{title[self.key[0]]} details", "Row details"
            )
        return self._info_popup

    def _show_information(self) -> None:
        self._select(self.key)
        self._details().present(f"{self.key[1]}\n\n{self._information}")

    def set_controls(
        self,
        controls: RowControls,
        generation: int,
        *,
        enabled: Callable[[RowKey, str], bool],
        busy: bool,
        cancellable: bool,
        refreshing: bool,
    ) -> None:
        show = (_CANCEL,) if busy and cancellable else () if busy else controls.buttons
        if self._generation != generation or show != self._button_specs:
            self._generation = generation
            self._button_specs = show
            self._replace_buttons(show, generation)
            self._sync_information()
        if busy:
            note = "Working..."
        elif refreshing:
            note = "Refreshing..."
        else:
            note = (controls.note or "").capitalize()
        if note != self._note_text:
            self._note_text = note
            self._note.setText(note)
            self._note.setVisible(bool(note))
        elif not note:
            self._note.hide()
        for spec in show:
            self._buttons[spec.id].setEnabled(
                spec.id == "cancel" or enabled(self.key, spec.id)
            )
        self._reflow()

    def _replace_buttons(self, specs: tuple[Button, ...], generation: int) -> None:
        focus_id = next(
            (name for name, button in self._buttons.items() if button.hasFocus()), None
        )
        for button in self._buttons.values():
            self._control_layout.removeWidget(button)
            self._name_box.removeWidget(button)
            if (
                self._info_popup is not None
                and button.parentWidget() is self._info_popup
            ):
                self._info_popup.dismiss()
                self._info_popup.header.removeWidget(button)
            button.setDisabled(True)
            button.hide()
            button.deleteLater()
        self._buttons.clear()
        for spec in specs:
            if spec.in_details:
                popup = self._details()
                button = _push(spec.label, popup)
                popup.header.addWidget(button)
            elif spec.id == "why":
                button = InfoButton(self._info.parentWidget())
                button.setAccessibleName(
                    f"Check why {_name(self.key)} is unavailable (no login)"
                )
                self._name_box.insertWidget(self._name_box.indexOf(self._info), button)
            else:
                button = _push(spec.label, self._control_box)
                button.setProperty("accent", spec.emphasized or spec.id == "up")
                button.setAccessibleName(f"{spec.label} {_name(self.key)}")
                self._control_layout.addWidget(button)
            button.setProperty("rowControl", spec.id)
            if spec.id in {"up", "down"}:
                metrics = button.fontMetrics()
                width = max(
                    metrics.horizontalAdvance(t) for t in ("Connect", "Disconnect")
                )
                button.setFixedWidth(max(96, width + 22))
            button.clicked.connect(
                lambda _checked=False, control=button, displayed=spec: self._clicked(
                    control, displayed, generation
                )
            )
            self._buttons[spec.id] = button
            button.show()
        if focus_id is not None:
            focus = self._buttons.get(
                focus_id, next(iter(self._buttons.values()), self)
            )
            focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def _clicked(self, button: QPushButton, spec: Button, generation: int) -> None:
        if self._buttons.get(spec.id) is button and button.isEnabled():
            if spec.in_details:
                self._details().dismiss()
            self._trigger(self, spec, generation)

    def _reflow(self) -> None:
        status_width = max(117, self._status.minimumSizeHint().width())
        needed = _NAME_WIDTH + status_width + 35 + self._control_box.sizeHint().width()
        below = self.width() < needed
        if below != self._reflowed:
            self._reflowed = below
            self._grid.removeWidget(self._control_box)
            if below:
                self._grid.addWidget(self._control_box, 1, 0, 1, 3, alignment=_RIGHT)
            else:
                self._grid.addWidget(self._control_box, 0, 2, alignment=_RIGHT)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow()

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._select(self.key)

    def set_selected(self, selected: bool) -> None:
        if self.property("selected") != selected:
            self.setProperty("selected", selected)
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.property("selected"):
            with QPainter(self) as painter:
                color = _accent(self.palette())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(
                    QRectF(1, 6, 2.5, self._line.height() - 12), 1.25, 1.25
                )


class _Page(QWidget):
    def __init__(self, title: str) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 14, 10)
        layout.setSpacing(9)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        label = _label(title)
        label.setObjectName("pageTitle")
        font = label.font()
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() * 1.52)
        else:
            font.setPixelSize(round(font.pixelSize() * 1.52))
        font.setWeight(QFont.Weight.DemiBold)
        label.setFont(font)
        heading.addWidget(label)
        self.summary = _label()
        self.summary.setObjectName("secondary")
        heading.addWidget(self.summary)
        top.addLayout(heading, 1)
        self.header = top
        top_widget = QWidget(self)
        top_widget.setLayout(top)
        top_widget.setMinimumHeight(51)
        layout.addWidget(top_widget)

        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setAccessibleName(title + " list")
        self.content = QWidget(self.scroll)
        self.content.setObjectName("pageRows")
        self.rows = QVBoxLayout(self.content)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(1)
        self.rows.setAlignment(_TOP)
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)

        self.empty = _label(wrap=True)
        self.empty.setObjectName("emptyPage")
        self.empty.setContentsMargins(12, 14, 12, 14)

    def place(self, widgets: list[QWidget], empty: str) -> None:
        if not widgets:
            self.empty.setText(empty)
            widgets = [self.empty]
        wanted = set(widgets)
        for index in reversed(range(self.rows.count())):
            widget = self.rows.itemAt(index).widget()
            if widget not in wanted:
                self.rows.removeWidget(widget)
                widget.hide()
        for index, widget in enumerate(widgets):
            if self.rows.indexOf(widget) != index:
                self.rows.insertWidget(index, widget)
            widget.show()


def _stamp(path: str) -> tuple[int, int, int, int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


class Window(QMainWindow):
    """Application window with a shared runner, poller and action controller."""

    quit_finished = Signal()

    def __init__(
        self,
        *,
        program: Sequence[str] | None = None,
        runner: Runner | None = None,
        terminal_provider: Callable[[], handoff.Terminal | None] | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("TunnelHolder")
        self.resize(940, 654)
        self.setMinimumSize(660, 435)
        self.latest_snapshot: Snapshot | None = None
        self.config_path: str | None = None
        self._config_exists = False
        self._finding_config = False
        self._checking_config = False
        self._validation_pending = False
        self._config_stamp = None
        self._version: str | None = None
        self._blocked = False
        self._status_error = False
        self._status_notice: _Notice | None = None
        self._config_notice: _Notice | None = None
        self._row_notices: dict[RowKey, _Notice] = {}
        self._busy: set[RowKey] = set()
        self._verify_updates: dict[RowKey, str] = {}
        self._action_generations: dict[RowKey, int] = {}
        self._selected: RowKey | None = None
        self._collapsed: set[str] = set()
        self._rows: dict[RowKey, _Row] = {}
        self._groups: dict[str, _Row] = {}
        self._controls: dict[RowKey, RowControls] = {}
        self._close_hides = False
        self._quitting = False
        self._shutdown_complete = False
        self._connection_prompt: _ConnectionPrompt | None = None
        self._quit_prompt: QMessageBox | None = None
        self._shown_once = False

        self.log = ActivityLog(self)
        if runner is None:
            runner = Runner(parent=self) if program is None else Runner(program, self)
        self.runner = LoggedRunner(runner, self.log, self._watch_changed)
        self.poller = Poller(self.runner, parent=self)
        self.poller.pause()

        def default_terminal() -> handoff.Terminal | None:
            return handoff.choose("Terminal" if sys.platform == "darwin" else "auto")

        self.actions = Actions(
            self.runner,
            self.poller,
            lambda: self.config_path,
            terminal_provider or default_terminal,
            self,
        )
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._watch_changed)
        self._watcher.directoryChanged.connect(self._watch_changed)
        self._build_window()

        self.poller.polled.connect(self._polled)
        self.poller.poll_failed.connect(self._poll_failed)
        self.actions.targets_changed.connect(self._targets_changed)
        self.actions.busy_changed.connect(self._busy_changed)
        self.actions.finished.connect(self._action_finished)
        self.actions.handoff_finished.connect(self._handoff_finished)
        self._read_config_path()

    def _build_window(self) -> None:
        central = QWidget(self)
        central.setObjectName("shell")
        self.setCentralWidget(central)
        self._shell = QVBoxLayout(central)
        self._shell.setContentsMargins(0, 0, 0, 0)
        self._shell.setSpacing(0)
        self._build_toolbar(central)

        frame = QHBoxLayout()
        frame.setSpacing(0)
        self._sidebar = self._build_sidebar(central)
        frame.addWidget(self._sidebar)
        main = QVBoxLayout()
        main.setSpacing(0)
        self._banner_scroll = QScrollArea(central)
        self._banner_scroll.hide()
        self._banner_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._banner_scroll.setWidgetResizable(True)
        self._banner_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._banner_scroll.setAccessibleName("Status and configuration messages")
        self._notices = QWidget(self._banner_scroll)
        self._notices.setObjectName("pageRows")
        alerts = QVBoxLayout(self._notices)
        alerts.setContentsMargins(18, 10, 14, 0)
        alerts.setSpacing(4)
        self._status_banner = _NoticePanel()
        self._config_banner = _NoticePanel()
        self._interlock = _label("Configuration changed: refreshing")
        self._interlock.setObjectName("interlock")
        alerts.addWidget(self._status_banner)
        alerts.addWidget(self._config_banner)
        alerts.addWidget(self._interlock)
        self._banner_scroll.setWidget(self._notices)
        main.addWidget(self._banner_scroll)

        self._stack = QStackedWidget(central)
        self._pages = {}
        for kind, title in _PAGES.items():
            self._pages[kind] = _Page(title)
            self._stack.addWidget(self._pages[kind])
        self._build_grouping(self._pages["tunnel"])
        main.addWidget(self._stack, 1)
        frame.addLayout(main, 1)
        self._shell.addLayout(frame, 1)

        self.log.setMaximumHeight(180)
        self.log.close_requested.connect(self._hide_log)
        self._shell.addWidget(self.log)
        self.log.hide()
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.activated.connect(self._hide_log)
        self._escape.setEnabled(False)

        self._build_footer(central)
        self._apply_palette()
        self._render_rows()

    def _build_toolbar(self, parent: QWidget) -> None:
        toolbar = QWidget(parent)
        toolbar.setObjectName("toolbar")
        bar = QHBoxLayout(toolbar)
        bar.setContentsMargins(14, 7, 14, 7)
        bar.setSpacing(6)
        toolbar.setMinimumHeight(46)
        title = _label("TunnelHolder")
        title.setObjectName("appTitle")
        bar.addWidget(title)
        bar.addStretch()
        self._refresh_button = _push("Refresh", toolbar)
        self._refresh_button.clicked.connect(self.refresh)
        bar.addWidget(self._refresh_button)
        self._diagnose_button = _push("Diagnose", toolbar)
        self._diagnose_button.clicked.connect(lambda: diagnose.open_diagnose(self))
        bar.addWidget(self._diagnose_button)
        self._log_button = _push("Log", toolbar)
        self._log_button.setMinimumWidth(78)
        self._log_button.clicked.connect(self.toggle_log)
        bar.addWidget(self._log_button)

        menu_button = QToolButton(toolbar)
        menu_button.setObjectName("windowMenu")
        menu_button.setText("Menu")
        font = self._refresh_button.font()
        font.setPointSizeF(font.pointSizeF() + 1)
        menu_button.setFont(font)
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(menu_button)
        font.setPointSizeF(max(15, font.pointSizeF() + 1))
        menu.setFont(font)
        menu_button.setMenu(menu)
        self._refresh_menu = self._menu_action(menu, "Refresh", self.refresh, "Ctrl+R")
        self._diagnose_menu = self._menu_action(
            menu, "Diagnose...", lambda: diagnose.open_diagnose(self)
        )
        self._menu_action(
            menu, "Settings...", lambda: settings.open_settings(self), "Ctrl+,"
        )
        self._menu_action(
            menu, "Check for Updates...", lambda: updates.open_updates(self)
        )
        menu.addSeparator()
        self._menu_action(
            menu, "Quit", self.request_quit, QKeySequence.StandardKey.Quit
        )
        bar.addWidget(menu_button)
        self._shell.addWidget(toolbar)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.toggle_log)

    def _menu_action(
        self,
        menu: QMenu,
        text: str,
        slot: Callable[[], None],
        shortcut: str | QKeySequence.StandardKey | None = None,
    ) -> QAction:
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(slot)
        menu.addAction(action)
        self.addAction(action)
        return action

    def _build_sidebar(self, parent: QWidget) -> QWidget:
        sidebar = QWidget(parent)
        sidebar.setObjectName("sidebar")
        metrics = sidebar.fontMetrics()
        sidebar.setFixedWidth(max(154, metrics.horizontalAdvance("Connections") + 54))
        rail = QVBoxLayout(sidebar)
        rail.setContentsMargins(9, 16, 9, 12)
        rail.setSpacing(5)
        self._navigation = QButtonGroup(sidebar)
        self._navigation_buttons = {}
        for number, (kind, title) in enumerate(_PAGES.items(), 1):
            button = _push(title, sidebar)
            button.setObjectName("navigation")
            button.setCheckable(True)
            button.setIconSize(QSize(16, 16))
            button.setMinimumHeight(34)
            button.setChecked(number == 1)
            self._navigation.addButton(button)
            self._navigation_buttons[kind] = button
            button.clicked.connect(
                lambda _checked=False, page=kind: self._show_page(page)
            )
            shortcut = QShortcut(QKeySequence(f"Ctrl+{number}"), self)
            shortcut.activated.connect(
                lambda page=kind: self._show_page(page, focus=True)
            )
            rail.addWidget(button)
        rail.addStretch()
        return sidebar

    def _build_grouping(self, page: _Page) -> None:
        switch = LayoutSwitch(page)
        self._by_holder = switch.by_holder
        switch.changed.connect(self._render_rows)
        page.header.addWidget(switch, alignment=_MIDDLE)

    def _build_footer(self, parent: QWidget) -> None:
        footer = QWidget(parent)
        footer.setObjectName("footer")
        rows = QVBoxLayout(footer)
        rows.setContentsMargins(12, 6, 12, 6)
        rows.setSpacing(2)
        layout = QHBoxLayout()
        rows.addLayout(layout)
        layout.setSpacing(7)
        footer.setMinimumHeight(38)
        self._path_status = _label()
        self._path_status.setObjectName("secondary")
        layout.addWidget(self._path_status)
        self._config_link = ConfigLink(footer)
        self._config_link.clicked.connect(self._show_config_popup)
        layout.addWidget(self._config_link)
        self._config_popup = Popover(
            self._config_link, "Configuration", "Full configuration path", path=True
        )
        copy_button = _push("Copy path", self._config_popup)
        copy_button.clicked.connect(lambda: _copy(self.config_path or ""))
        self._config_popup.header.addWidget(copy_button)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self._config_button = _push("Open configuration", self._config_popup)
        self._config_button.clicked.connect(self._use_config_from_popup)
        actions.addWidget(self._config_button, 1)
        self._check_button = _push("Check configuration", self._config_popup)
        self._check_button.clicked.connect(self._check_config_from_popup)
        actions.addWidget(self._check_button, 1)
        self._config_popup.body.addLayout(actions)
        self._displayed_config: tuple[str | None, bool] | None = None
        layout.addStretch(1)
        self._version_label = _label()
        self._version_label.setObjectName("secondary")
        layout.addWidget(self._version_label)
        self._refresh_label = _label()
        self._refresh_label.setObjectName("secondary")
        layout.addWidget(self._refresh_label)
        self._tray_note = _label(
            "No system tray found: running as a window only, "
            "without desktop notifications.",
            wrap=True,
        )
        self._tray_note.setObjectName("secondary")
        self._tray_note.hide()
        rows.addWidget(self._tray_note)
        self._shell.addWidget(footer)

    def _show_config_popup(self) -> None:
        if self.config_path is not None:
            home = os.path.expanduser("~")
            path = self.config_path
            if home != "~" and path.startswith(home + os.sep):
                path = "~" + path[len(home) :]
            self._config_popup.present(path)

    def _use_config_from_popup(self) -> None:
        if self._config_popup.isVisible():
            self._config_popup.dismiss()
            self._use_config()

    def _check_config_from_popup(self) -> None:
        if self._config_popup.isVisible():
            self._config_popup.dismiss()
            self.check_configuration()

    def set_tray_note_visible(self, visible: bool) -> None:
        """Show the window-only explanation in the footer."""
        self._tray_note.setVisible(visible)

    def _apply_palette(self) -> None:
        palette = self.palette()
        base = palette.color(QPalette.ColorRole.Base)
        text = palette.color(QPalette.ColorRole.Text)
        teal = _accent(palette)
        band = _blend(base, palette.color(QPalette.ColorRole.Window), 0.60)
        band = _blend(band, QColor("#6082a8"), 0.08)
        border = _blend(band, text, 0.16)
        muted = _blend(base, text, 0.70)
        hover = _blend(base, teal, 0.08)
        selection = _blend(base, teal, 0.17)
        accent_control = _blend(base, teal, 0.15)
        warning = QColor("#f4bb70" if _dark(palette) else "#9b5200")
        caution = _blend(base, warning, 0.09)
        for kind, button in self._navigation_buttons.items():
            button.setIcon(_nav_icon(kind, teal))

        self.centralWidget().setStyleSheet(
            f"""
            #shell, #pageRows {{ background: {base.name()}; }}
            #toolbar, #sidebar, #footer, #activityLog {{
                background: {band.name()};
            }}
            #toolbar {{ border-bottom: 1px solid {border.name()}; }}
            #sidebar {{ border-right: 1px solid {border.name()}; }}
            #footer, #activityLog {{ border-top: 1px solid {border.name()}; }}
            #appTitle, #logTitle, #rowTitle, #noticeTitle {{ font-weight: 600; }}
            #secondary, #emptyPage {{ color: {muted.name()}; }}
            #secondary {{ font-size: 0.94em; }}
            QWidget[group="true"] {{
                border-radius: 4px; background: {band.name()};
            }}
            QPushButton, QToolButton#windowMenu {{
                min-height: 20px; padding: 3px 9px; border-radius: 4px;
                border: 1px solid {border.name()}; background: {base.name()};
            }}
            QPushButton:hover, QToolButton#windowMenu:hover {{
                background: {hover.name()};
            }}
            QPushButton:focus, QToolButton#windowMenu:focus, #groupToggle:focus {{
                border: 1px solid {teal.name()};
            }}
            QPushButton:pressed {{ background: {selection.name()}; }}
            QPushButton:disabled {{
                background: transparent; color: palette(mid);
            }}
            #toolbar QPushButton, #footer > QPushButton, #windowMenu {{
                background: transparent; border-color: transparent;
            }}
            #toolbar QPushButton:hover, #footer > QPushButton:hover,
            #windowMenu:hover {{ background: {hover.name()}; }}
            #toolbar QPushButton:focus, #footer > QPushButton:focus,
            #windowMenu:focus {{ border-color: {teal.name()}; }}
            #navigation {{
                min-height: 26px; padding: 3px 7px; text-align: left;
                border-color: transparent; background: transparent;
            }}
            #navigation:hover {{ background: {hover.name()}; }}
            #navigation:checked, QPushButton[accent="true"]:enabled {{
                color: {teal.name()}; background: {accent_control.name()};
                font-weight: 600;
            }}
            #navigation:focus {{ border-color: {teal.name()}; }}
            #groupToggle {{
                border: 1px solid transparent; background: transparent; padding: 0;
            }}
            #groupToggle:hover {{ background: {hover.name()}; }}
            QToolButton#windowMenu::menu-indicator {{ image: none; width: 0px; }}
            #rowInfo {{
                padding: 0; min-height: 0; border-color: transparent;
                background: transparent;
            }}
            #rowInfo:hover {{ background: {hover.name()}; }}
            #rowInfo:focus {{ border-color: {teal.name()}; }}
            #layoutMode {{
                min-width: 49px; min-height: 20px; padding: 4px 9px;
                border-radius: 11px; border-color: transparent;
                background: transparent;
            }}
            #layoutMode:checked {{ color: {teal.name()}; font-weight: 600; }}
            #layoutMode:focus {{ border-color: {teal.name()}; }}
            #footer #configFilename {{
                text-decoration: underline; color: {teal.name()}; text-align: left;
                min-height: 18px; padding: 2px 8px; border-radius: 4px;
            }}
            #footer #configFilename:disabled {{
                color: {muted.name()}; text-decoration: none;
            }}
            #anchoredPopup {{
                background: {base.name()}; border: 1px solid {border.name()};
                border-radius: 6px;
            }}
            #popupText {{ background: transparent; color: {text.name()}; }}
            #notice, #interlock {{
                border-radius: 4px; background: {band.name()};
            }}
            #notice[error="true"] {{ background: {caution.name()}; }}
            #interlock {{ padding: 7px 10px; font-weight: 600; }}
            """
        )

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self.centralWidget():
            self._apply_palette()

    def _show_page(self, kind: str, *, focus: bool = False) -> None:
        if self._stack.currentWidget() != self._pages[kind]:
            # Group headers on Tunnels share their keys with rows on Holders.
            if self._selected is not None:
                self._select_row(None)
            # Keep Qt from transferring focus to the first info button.
            focus = True
        self._navigation_buttons[kind].setChecked(True)
        self._stack.setCurrentWidget(self._pages[kind])
        if focus:
            self._navigation_buttons[kind].setFocus(Qt.FocusReason.ShortcutFocusReason)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._shown_once or self.latest_snapshot is not None:
            self.poller.request("window shown")
        self._shown_once = True

    def focus_row(self, key: RowKey | None) -> None:
        """Show and select the current row, expanding and scrolling as needed."""
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self._focus_current_row(key)

    def _focus_current_row(self, key: RowKey | None) -> None:
        current = key if key in self._controls and self._targets_ready() else None
        if current is None:
            self._select_row(None)
            return
        self._show_page(current[0])
        self._select_row(current)
        if current[0] == "tunnel":
            self._collapsed.discard(current[2])
            self._render_rows()
        row = self._rows[current]
        row.setFocus(Qt.FocusReason.OtherFocusReason)
        self._reveal_row(row)

    def _reveal_row(self, row: _Row) -> None:
        def reveal() -> None:
            if (
                self._selected == row.key
                and self._rows.get(row.key) is row
                and row.isVisible()
            ):
                self._pages[row.key[0]].scroll.ensureWidgetVisible(row, 0, 6)

        # Let the scroll area update its range after expanding a group.
        QTimer.singleShot(0, row, reveal)

    def _select_row(self, key: RowKey | None) -> None:
        self._selected = key
        for row in (*self._rows.values(), *self._groups.values()):
            row.set_selected(row.key == key)

    def _toggle_group(self, name: str) -> None:
        if name in self._collapsed:
            self._collapsed.remove(name)
        else:
            self._collapsed.add(name)
        self._render_rows()

    def toggle_log(self) -> None:
        if self.log.isHidden():
            self.log.show()
            self._log_button.setText("Hide log")
            self._escape.setEnabled(True)
            self.log.view.setFocus(Qt.FocusReason.ShortcutFocusReason)
        else:
            self._hide_log()

    def _hide_log(self) -> None:
        self.log.hide()
        self._log_button.setText("Log")
        self._escape.setEnabled(False)
        self._log_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _render_rows(self) -> None:
        self._retire_stale_connection_prompt()
        snapshot = self.latest_snapshot
        grouped = self._by_holder.isChecked()
        displayed = {kind: [] for kind in _PAGES}
        holders: dict[str, list[_Row]] = defaultdict(list)
        if snapshot:
            collections = (
                snapshot.holders,
                snapshot.routes,
                snapshot.keys,
                snapshot.tunnels,
            )
            for collection in collections:
                for data in collection.values():
                    key = data.key
                    row = self._rows.get(key)
                    if row is None:
                        row = _Row(key, self._trigger, self._select_row)
                        self._rows[key] = row
                    row.set_observation(
                        data,
                        update_to=self._update_version(key),
                        grouped=grouped and key[0] == "tunnel",
                    )
                    row.set_selected(key == self._selected)
                    self._render_controls(row)
                    if grouped and isinstance(data, Tunnel):
                        holders[data.holder].append(row)
                    else:
                        displayed[key[0]].append(row)

            for name in dict.fromkeys((*snapshot.holders, *holders)):
                if name not in holders:
                    continue
                group = self._groups.get(name)
                if group is None:
                    group = _Row(
                        ("holder", name),
                        self._trigger,
                        self._select_row,
                        lambda holder_name=name: self._toggle_group(holder_name),
                    )
                    self._groups[name] = group
                # A missing holder remains read-only and explains the unknown state.
                holder = snapshot.holders.get(name)
                group.set_observation(
                    holder or Holder(name, "", "unreachable", None),
                    expanded=name not in self._collapsed,
                    update_to=self._update_version(group.key),
                )
                group.set_selected(group.key == self._selected)
                self._render_controls(group)
                displayed["tunnel"].append(group)
                if name not in self._collapsed:
                    displayed["tunnel"].extend(holders[name])

        for key in self._rows.keys() - self._controls.keys():
            row = self._rows[key]
            if key in self._busy or key in self._row_notices:
                row.set_unobserved()
                row.set_selected(False)
                self._render_controls(row)
                displayed[key[0]].append(row)
            else:
                del self._rows[key]
                row.deleteLater()

        for kind, page in self._pages.items():
            name = _PAGES[kind].lower()
            empty = f"No {name} configured."
            if snapshot is None:
                empty = (
                    "Waiting for status."
                    if self._config_exists
                    else (
                        "To create a starter file, choose the configuration filename "
                        "below. "
                        "Creating the starter configuration immediately checks "
                        "the example holders, including office-vm over SSH. "
                        "To review it first, quit the app, run th config init "
                        "in a terminal and edit the file before reopening the app."
                        if self.config_path
                        else "Waiting for configuration."
                    )
                )
                if self._blocked:
                    empty = "TunnelHolder setup needs attention."
            page.summary.setText(self._summary(kind, snapshot))
            page.place(displayed[kind], empty)

        grouped_holders = (
            {row.holder for row in snapshot.tunnels.values()} if snapshot else set()
        )
        for name in self._groups.keys() - grouped_holders:
            self._groups.pop(name).deleteLater()
        if self._selected not in self._controls:
            self._selected = None
        self._render_banners()
        self._render_footer()

    @staticmethod
    def _summary(kind: str, snapshot: Snapshot | None) -> str:
        if snapshot is None:
            return " "
        if kind == "tunnel":
            counts: dict[str, int] = defaultdict(int)
            for row in snapshot.tunnels.values():
                counts[row.state] += 1
            return (
                " · ".join(
                    f"{counts[state]} {state}"
                    for state in ("up", "degraded", "down", "unknown")
                    if counts[state]
                )
                or "No tunnels"
            )
        if kind == "holder":
            return f"{len(snapshot.holders)} configured"
        if kind == "route":
            opened = sum(row.connection == "open" for row in snapshot.routes.values())
            return f"{opened} open"
        return f"{sum(row.authorized for row in snapshot.keys.values())} authorized"

    def _targets_ready(self) -> bool:
        return (
            not self._quitting
            and not self._blocked
            and not self._status_error
            and self.actions.targets_valid()
            and self.latest_snapshot is not None
            and self.latest_snapshot.generation == self.poller.generation
        )

    def _update_version(self, key: RowKey) -> str | None:
        if self.latest_snapshot and any(
            spec.id == "update"
            for spec in self._controls.get(key, RowControls()).buttons
        ):
            return self.latest_snapshot.version
        return None

    def _action_enabled(self, key: RowKey, operation: str) -> bool:
        if self.actions.update_conflict(key, operation):
            return False
        if _CONFIRM_OPERATIONS.get(key[0]) == operation:
            return (
                self._confirmation_target(key, operation, self.poller.generation, None)
                is not None
            )
        return (
            self._targets_ready()
            and key in self._controls
            and not self.actions.busy(key)
            and (operation in _PENDING_SAFE or not self.actions.refresh_pending(key))
        )

    def _render_controls(self, row: _Row) -> None:
        key = row.key
        generation = (
            self.latest_snapshot.generation
            if self.latest_snapshot
            else self.poller.generation
        )
        controls = self._controls.get(key, RowControls())
        row.set_controls(
            controls,
            generation,
            enabled=self._action_enabled,
            busy=self.actions.busy(key),
            cancellable=self.actions.cancellable(key),
            refreshing=self.actions.refresh_pending(key),
        )
        notice = self._row_notices.get(key)
        offer = notice.offer if notice else None
        action = None
        if offer is not None:
            action = (
                "Run in terminal",
                lambda: self._run_offer(key, offer),
            )
        row.notice.show_notice(
            notice, action=action, dismiss=lambda: self._dismiss_row(key)
        )
        if offer is not None:
            row.notice.set_action_enabled(self._action_enabled(key, offer.button_id))

    def _render_banners(self) -> None:
        self._status_banner.show_notice(self._status_notice)
        config = self._config_notice
        if (
            self._status_error
            and self._status_notice
            and config
            and config.lines
            and config.lines == self._status_notice.lines
        ):
            config = None
        self._config_banner.show_notice(config, dismiss=self._dismiss_config)
        refreshing = (
            self._config_exists
            and self.poller.generation > 0
            and not self.actions.targets_valid()
            and not self._blocked
        )
        self._interlock.setVisible(refreshing)
        self._banner_scroll.setVisible(
            refreshing
            or self._status_notice is not None
            or self._config_notice is not None
        )
        self._size_banners()

    def _size_banners(self) -> None:
        if not self._banner_scroll.isHidden():
            alerts = self._notices.layout()
            width = max(100, self.width() - self._sidebar.width() - 14)
            height = alerts.heightForWidth(width) if alerts.hasHeightForWidth() else -1
            self._banner_scroll.setFixedHeight(
                min(150, max(height, alerts.sizeHint().height()))
            )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._size_banners()

    def _render_footer(self) -> None:
        config = (self.config_path, self._config_exists)
        if config != self._displayed_config or self._finding_config or self._quitting:
            self._config_popup.hide()
        self._displayed_config = config
        self._path_status.setText(
            "Finding configuration..."
            if self._finding_config
            else "Configuration unavailable"
        )
        self._path_status.setVisible(self.config_path is None)
        self._config_link.setVisible(self.config_path is not None)
        self._config_link.setEnabled(not self._finding_config and not self._quitting)
        if self.config_path is not None:
            filename = Path(self.config_path).name or self.config_path
            self._config_link.set_filename(filename)
            self._config_link.setToolTip(
                _tooltip("Show configuration path and actions")
            )
        self._config_button.setText(
            "Open configuration" if self._config_exists else "Create configuration"
        )
        self._config_button.setVisible(self.config_path is not None)
        self._config_button.setEnabled(
            not self._quitting
            and not self._finding_config
            and (self._config_exists or not self._blocked)
        )
        self._check_button.setVisible(self._config_exists)
        self._check_button.setEnabled(self._can_check())
        self._diagnose_button.setEnabled(not self._blocked)
        self._diagnose_menu.setEnabled(not self._blocked)
        self._refresh_button.setEnabled(not self._finding_config and not self._quitting)
        self._refresh_menu.setEnabled(self._refresh_button.isEnabled())
        self._version_label.setText(
            f"TunnelHolder {self._version}" if self._version else ""
        )
        if self.latest_snapshot:
            moment = QDateTime.fromMSecsSinceEpoch(
                round(self.latest_snapshot.taken_at * 1000)
            ).time()
            time = QLocale().toString(moment, "HH:mm:ss")
            self._refresh_label.setText(f"Refreshed {time}")
        else:
            self._refresh_label.clear()

    def _can_check(self) -> bool:
        return (
            self._config_exists
            and not self._checking_config
            and not self._blocked
            and not self._quitting
        )

    def refresh(self) -> None:
        if self._quitting or self._finding_config:
            return
        self._clear_action_failures()
        if not self._config_exists:
            self._read_config_path()
            return
        try:
            os.stat(self.config_path)
        except FileNotFoundError:
            self._watch_changed()
            self._read_config_path()
            return
        except OSError:
            # Let status report access errors instead of offering to create a file.
            pass
        self.poller.request("refresh")

    def _read_config_path(self) -> None:
        if self._finding_config:
            return
        self._finding_config = True
        self._render_footer()
        self.runner.start(commands.config_path()).finished.connect(
            self._config_path_found
        )

    def _config_path_found(self, result: Result) -> None:
        if self._quitting:
            return
        self._finding_config = False
        envelope = result.envelope
        if envelope is not None:
            self._version = envelope["tunnelholder"]
        if not result.ok or envelope is None:
            self._blocked = result.failure in _COMPATIBILITY_ERRORS
            self._config_notice = _Notice(
                "Could not read the configuration path", _result_lines(result)
            )
        else:
            path = envelope["data"].get("path")
            exists = envelope["data"].get("exists")
            if (
                not isinstance(path, str)
                or "\0" in path
                or not Path(path).is_absolute()
                or type(exists) is not bool
            ):
                self._config_notice = _Notice(
                    "TunnelHolder returned an invalid configuration path."
                )
            else:
                self.config_path = path
                self._config_exists = exists
                self._blocked = False
                self._config_notice = None
                if exists:
                    if self.poller.generation == 0:
                        self._config_stamp = _stamp(path)
                    self._watch_paths(path)
                    self._watch_changed(path)
                    self.poller.resume()
                else:
                    self.poller.pause()
                    if self.actions.targets_valid():
                        self.actions.config_changed()
                    self._config_stamp = None
                    self._validation_pending = False
                    self.latest_snapshot = None
                    self._controls.clear()
                    self._status_notice = None
                    self._status_error = False
        self._render_rows()

    def _use_config(self) -> None:
        path = self.config_path
        if path is None or self._finding_config or self._quitting:
            return
        if self._config_exists:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                self._config_notice = _Notice(
                    "Could not open the configuration", (("", path),)
                )
                self._render_banners()
        elif not self._blocked:
            self._finding_config = True
            self._config_notice = None
            self._render_banners()
            self._render_footer()
            self.runner.start(commands.config_init()).finished.connect(
                self._config_created
            )

    def _config_created(self, result: Result) -> None:
        if self._quitting:
            return
        self._finding_config = False
        if result.ok:
            self._read_config_path()
        else:
            self._blocked = self._blocked or result.failure in _COMPATIBILITY_ERRORS
            self._config_notice = _Notice(
                "Could not create the configuration", _result_lines(result)
            )
            self._render_rows()

    def _watch_paths(self, path: str) -> None:
        parent = str(Path(path).parent)
        if parent not in self._watcher.directories():
            self._watcher.addPath(parent)
        if self._config_stamp is not None and path not in self._watcher.files():
            self._watcher.addPath(path)

    def _watch_changed(self, _watched_path: str | None = None) -> None:
        path = self.config_path
        if not self._config_exists or path is None or self._quitting:
            return
        previous = self._config_stamp
        stamp = _stamp(path)
        self._config_stamp = stamp
        if previous and (stamp is None or stamp[:2] != previous[:2]):
            if path in self._watcher.files():
                self._watcher.removePath(path)
        self._watch_paths(path)
        if previous != stamp:
            self._config_notice = None
            self.actions.config_changed()
            # Actions queues a generation-fresh poll, including behind a running poll.
            self._start_config_check()

    def check_configuration(self) -> None:
        if self._can_check():
            self._clear_action_failures()
            self._start_config_check()

    def _start_config_check(self) -> None:
        if self._checking_config:
            self._validation_pending = True
            return
        self._checking_config = True
        self._render_banners()
        self._render_footer()
        generation = self.poller.generation
        self.runner.start(commands.config_check()).finished.connect(
            lambda result: self._config_checked(generation, result)
        )

    def _config_checked(self, generation: int, result: Result) -> None:
        self._checking_config = False
        if self._quitting:
            return
        if self._config_exists and generation == self.poller.generation:
            self._config_notice = (
                _Notice("Configuration is valid.", error=False)
                if result.ok
                else _Notice("Configuration check failed", _result_lines(result))
            )
        if self._validation_pending:
            self._validation_pending = False
            self._start_config_check()
        self._render_banners()
        self._render_footer()

    def _dismiss_config(self) -> None:
        self._config_notice = None
        self._render_banners()

    def _polled(self, snapshot: Snapshot, _changes: list) -> None:
        if self._quitting or snapshot.generation != self.poller.generation:
            return
        self.latest_snapshot = snapshot
        self._version = snapshot.version
        self._blocked = False
        self._status_error = False
        self._controls = buttons(snapshot)
        self._verify_holder_updates(snapshot)
        self._drop_offers()
        notice = (
            None
            if snapshot.complete
            else _Notice("Status unavailable", _problems(snapshot.problems))
        )
        if notice != self._status_notice:
            self._status_notice = notice
        self._render_rows()

    def _verify_holder_updates(self, snapshot: Snapshot) -> None:
        for key, version in list(self._verify_updates.items()):
            if self.actions.busy(key) or self.poller.refresh_pending(key):
                continue
            del self._verify_updates[key]
            row = snapshot.holders.get(key[1])
            verified = (
                row is not None and row.state == "running" and row.version == version
            )
            message = (
                f"Verified TunnelHolder {version} on {key[1]}."
                if verified
                else f"Could not verify TunnelHolder {version} on {key[1]}."
            )
            self.log.append(message)
            self._row_notices[key] = _HolderVerification(
                message, error=not verified, holder=row
            )

    def _poll_failed(self, result: Result) -> None:
        if self._quitting:
            return
        self._dismiss_connection_prompt()
        for key in self._verify_updates:
            if not self.actions.busy(key):
                message = f"Waiting for a successful status check to verify {key[1]}."
                self.log.append(message)
                self._row_notices[key] = _TargetNotice(message, error=True)
        if result.envelope is not None:
            self._version = result.envelope["tunnelholder"]
        self._blocked = self._blocked or result.failure in _COMPATIBILITY_ERRORS
        self._status_error = (
            result.exit_code == 2 and result.failure not in _COMPATIBILITY_ERRORS
        )
        if self._blocked:
            title = "TunnelHolder setup needs attention"
        elif self._status_error:
            title = "Configuration error"
        else:
            title = "Status unavailable"
        notice = _PollFailure(title, _result_lines(result))
        if notice != self._status_notice:
            self._status_notice = notice
        self._render_rows()

    def _targets_changed(self, current: bool) -> None:
        if self._quitting:
            return
        if not current:
            self._verify_updates.clear()
            self._dismiss_connection_prompt()
            self._drop_offers(all_offers=True)
            self._select_row(None)
        self._render_action_states()
        self._render_banners()

    def _drop_offers(self, *, all_offers: bool = False) -> None:
        for key, notice in list(self._row_notices.items()):
            if all_offers and isinstance(notice, _TargetNotice):
                del self._row_notices[key]
            elif (
                isinstance(notice, _HolderVerification)
                and self.latest_snapshot is not None
                and self.latest_snapshot.holders.get(key[1]) != notice.holder
            ):
                del self._row_notices[key]
            elif (
                all_offers
                and isinstance(notice, _ActionFailure)
                and self.latest_snapshot is not None
                and self.latest_snapshot.generation != self.poller.generation
            ):
                self._row_notices[key] = _historical_failure(notice)
            elif notice.offer is not None and (
                all_offers
                or not any(
                    spec.id == notice.offer.button_id
                    for spec in self._controls.get(key, RowControls()).buttons
                )
            ):
                self._row_notices[key] = replace(notice, offer=None)

    def _render_action_states(self) -> None:
        self._retire_stale_connection_prompt()
        for row in (*self._rows.values(), *self._groups.values()):
            self._render_controls(row)

    def _busy_changed(self, key: RowKey, busy: bool) -> None:
        if busy:
            self._busy.add(key)
        else:
            self._busy.discard(key)
        if not self._quitting:
            self._render_action_states()

    def _trigger(self, row: _Row, spec: Button, generation: int) -> None:
        key = row.key
        if row is not self._rows.get(key) and row is not self._groups.get(key[1]):
            return
        if spec.id == "cancel":
            self._cancel_action(key)
            return
        self._watch_changed()
        if not self._targets_ready() or generation != self.poller.generation:
            return
        if spec.id == "copy-alias":
            self._select_row(key)
            alias = self.actions.copy_alias(key, generation=generation)
            if alias is not None:
                _copy(alias)
                self._clear_action_failures()
        else:
            self._start_action(key, spec.id, generation, terminal=spec.terminal_only)

    def _cancel_action(self, key: RowKey) -> None:
        if not self._quitting and self.actions.cancellable(key):
            self._select_row(key)
            self.actions.cancel(key)
            self._clear_action_failures()

    def _run_offer(self, key: RowKey, offer: _Offer) -> None:
        self._watch_changed()
        notice = self._row_notices.get(key)
        if notice and notice.offer is offer and self._targets_ready():
            self._start_action(
                key,
                offer.button_id,
                offer.generation,
                terminal=True,
                offer=offer,
            )

    def _start_action(
        self,
        key: RowKey,
        button_id: str,
        generation: int,
        *,
        terminal: bool,
        offer: _Offer | None = None,
    ) -> None:
        self._select_row(key)
        if _CONFIRM_OPERATIONS.get(key[0]) == button_id:
            self._confirm_connection_action(key, button_id, generation, offer)
        else:
            self._dispatch_action(key, button_id, generation, terminal, offer)

    def _confirmation_target(
        self, key: RowKey, operation: str, generation: int, offer: _Offer | None
    ) -> tuple[Tunnel | Route | Holder, Holder | None] | None:
        snapshot = self.latest_snapshot
        if (
            snapshot is None
            or not self._targets_ready()
            or isinstance(self._status_notice, _PollFailure)
            or self.actions.update_conflict(key, operation)
            or generation != snapshot.generation
            or self.actions.busy(key)
            or self.actions.refresh_pending(key)
            or not any(
                spec.id == operation
                for spec in self._controls.get(key, RowControls()).buttons
            )
        ):
            return None
        if offer is not None:
            notice = self._row_notices.get(key)
            if notice is None or notice.offer is not offer:
                return None
        if key[0] == "holder":
            target = snapshot.holders.get(key[1])
            return (target, None) if target is not None else None
        if key[0] == "route":
            route = snapshot.routes.get(key[1])
            return (route, None) if route is not None else None
        if key[0] != "tunnel":
            return None
        tunnel = snapshot.tunnels.get((key[1], key[2]))
        holder = snapshot.holders.get(key[2])
        if tunnel is None or holder is None or self.actions.busy(holder.key):
            return None
        # All Tailscale rows on this holder operate on the same daemon.
        if tunnel.kind == "tailscale" and any(
            other[0] == "tunnel"
            and other[2] == tunnel.holder
            and (peer := snapshot.tunnels.get((other[1], other[2]))) is not None
            and peer.kind == tunnel.kind
            for other in self._busy
        ):
            return None
        return tunnel, holder

    def _confirm_connection_action(
        self, key: RowKey, operation: str, generation: int, offer: _Offer | None
    ) -> None:
        selection = self._confirmation_target(key, operation, generation, offer)
        if selection is None or self._quit_prompt is not None:
            return
        if self._connection_prompt is not None:
            prompt = self._connection_prompt
            if not self._confirmation_is_current(prompt):
                self._dismiss_connection_prompt()
                return
            self._focus_current_row(prompt.target.key)
            prompt.dialog.raise_()
            prompt.dialog.activateWindow()
            return

        dialog = QMessageBox(self)
        dialog.setModal(False)
        dialog.setTextFormat(_PLAIN)
        target, holder = selection
        version = self._update_version(key)
        if isinstance(target, Holder):
            dialog.setObjectName("updateHolderPrompt")
            dialog.setWindowTitle("Update holder?")
            dialog.setText(
                f'Update "{target.name}" from {target.version} to {version}?'
            )
            warning = "Update all clients first to avoid incompatibility."
            if target.kind == "lima":
                warning += " Lima dependencies and Tailscale may also update."
            dialog.setInformativeText(warning)
            label = "Update"
        elif isinstance(target, Tunnel):
            dialog.setObjectName("disconnectPrompt")
            dialog.setWindowTitle("Disconnect tunnel?")
            dialog.setText(f'Disconnect "{target.name}" on "{target.holder}"?')
            label = "Disconnect"
        else:
            dialog.setObjectName("closeConnectionPrompt")
            dialog.setWindowTitle("Close SSH connection?")
            via = (
                "Direct connection" if target.via == "direct" else f'Via "{target.via}"'
            )
            details = (
                f'Destination "{target.destination}" · {via}'
                if target.destination
                else via
            )
            dialog.setText(
                f'Close the shared SSH connection "{target.alias}"?\n{details}'
            )
            label = "Close connection"
        confirm = dialog.addButton(label, QMessageBox.ButtonRole.DestructiveRole)
        keep = dialog.addButton(
            "Cancel" if isinstance(target, Holder) else "Keep connected",
            QMessageBox.ButtonRole.RejectRole,
        )
        dialog.setDefaultButton(keep)
        dialog.setEscapeButton(keep)
        prompt = _ConnectionPrompt(
            dialog, generation, operation, target, holder, offer, version
        )
        self._connection_prompt = prompt

        def answered(_result: int) -> None:
            dialog.deleteLater()
            if self._connection_prompt is not prompt:
                return
            self._connection_prompt = None
            if dialog.clickedButton() is not confirm:
                return
            self._watch_changed()
            if self._confirmation_is_current(prompt):
                self._dispatch_action(
                    key, operation, generation, offer is not None, offer
                )

        dialog.finished.connect(answered)
        # A modeless dialog lets polling and unrelated window actions continue.
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _confirmation_is_current(self, prompt: _ConnectionPrompt) -> bool:
        selection = self._confirmation_target(
            prompt.target.key, prompt.operation, prompt.generation, prompt.offer
        )
        if selection is None:
            return False
        target, holder = selection
        previous = prompt.target
        if isinstance(previous, Holder):
            return target == previous and prompt.version == self._update_version(
                previous.key
            )
        if isinstance(previous, Route) and isinstance(target, Route):
            # A decrease can reveal a new master when the status omits its PID.
            if replace(target, age=previous.age) != previous:
                return False
            if previous.age is None or target.age is None:
                return previous.age == target.age
            if target.age < previous.age:
                return False
            prompt.target = target
            return True
        return target == previous and holder == prompt.holder

    def _retire_stale_connection_prompt(self) -> None:
        if self._connection_prompt is not None and not self._confirmation_is_current(
            self._connection_prompt
        ):
            self._dismiss_connection_prompt()

    def _dismiss_connection_prompt(self) -> None:
        if self._connection_prompt is not None:
            prompt = self._connection_prompt
            self._connection_prompt = None
            prompt.dialog.reject()

    def _dispatch_action(
        self,
        key: RowKey,
        button_id: str,
        generation: int,
        terminal: bool,
        offer: _Offer | None,
    ) -> None:
        if self.actions.busy(key):
            return
        try:
            accepted = (
                self.actions.run_in_terminal(
                    key,
                    button_id,
                    generation=generation,
                    offer=offer.invocation if offer is not None else None,
                )
                if terminal
                else self.actions.run(key, button_id, generation=generation) is not None
            )
        except ValueError as error:
            self._row_notices[key] = _Notice(
                "Could not run the action", ((str(error), None),)
            )
            self._render_action_states()
            return
        if accepted:
            self._action_generations[key] = generation
            if button_id == "update" and self.latest_snapshot:
                self._verify_updates[key] = self.latest_snapshot.version
            self._clear_action_failures()

    def _clear_action_failures(self) -> None:
        expired = {
            key
            for key, notice in self._row_notices.items()
            if isinstance(notice, _ActionFailure)
        }
        if not expired:
            return
        for key in expired:
            del self._row_notices[key]
        if expired.difference(self._controls):
            self._render_rows()
        else:
            self._render_action_states()

    def _action_finished(
        self, key: RowKey, button_id: str, result: Result, offer: Invocation | None
    ) -> None:
        generation = self._action_generations.pop(key, self.poller.generation)
        if self._quitting:
            return
        # A result can arrive before the watcher reports a save.
        self._watch_changed()
        if button_id == "update":
            self.log.append(f"Update {key[1]} · {result.message}")
            if result.stdout.strip():
                self.log.append(result.stdout.strip())
            if result.ok and key in self._verify_updates:
                self._store_notice(
                    key, _TargetNotice("Verifying holder update...", error=False)
                )
                return
            self._verify_updates.pop(key, None)
        if button_id == "why" and generation != self.poller.generation:
            self._render_rows()
            return
        if button_id == "why" and result.envelope is not None:
            try:
                reason = holder_reason(result.envelope, key[1])
                notice = _TargetNotice(
                    f"Why {_name(key)}?",
                    ((reason.message, reason.fix),),
                    error=not result.ok,
                )
            except (KeyError, TypeError):
                notice = _Notice(
                    "Could not read the holder check", _result_lines(result)
                )
        elif result.ok:
            notice = None
            if (
                button_id == "open"
                and generation == self.poller.generation
                and result.envelope
            ):
                match result.envelope["data"].get("routes"):
                    case [
                        {"alias": alias, "result": "no shared connection configured"}
                    ] if alias == key[1]:
                        notice = _TargetNotice(
                            "No shared connection configured.", error=False
                        )
        else:
            terminal_offer = (
                _Offer(button_id, generation, offer) if offer is not None else None
            )
            notice = _ActionFailure(
                "Action failed", _result_lines(result), terminal_offer
            )
            if generation != self.poller.generation:
                notice = _historical_failure(notice)
        self._store_notice(key, notice)

    def _handoff_finished(
        self, key: RowKey, _button_id: str, copy_text: str | None
    ) -> None:
        self._action_generations.pop(key, None)
        if self._quitting:
            return
        if copy_text is not None:
            self._store_notice(
                key, _TerminalFailure("Could not open a terminal", (("", copy_text),))
            )
        elif isinstance(self._row_notices.get(key), _TerminalFailure):
            self._store_notice(key, None)

    def _store_notice(self, key: RowKey, notice: _Notice | None) -> None:
        if notice is None:
            self._row_notices.pop(key, None)
        else:
            self._row_notices[key] = notice
        if key in self._controls:
            self._render_action_states()
        else:
            self._render_rows()

    def _dismiss_row(self, key: RowKey) -> None:
        self._store_notice(key, None)

    def set_close_hides(self, enabled: bool) -> None:
        """Allow the tray to hide the window when the user closes it."""
        self._close_hides = enabled

    def closeEvent(self, event) -> None:
        if self._shutdown_complete:
            event.accept()
            return
        event.ignore()
        self._dismiss_connection_prompt()
        if self._close_hides and not self._quitting:
            self.hide()
        else:
            self.request_quit()

    def request_quit(self) -> None:
        """Confirm active work and keep Qt alive until the runner finishes."""
        if self._quitting:
            return
        self._dismiss_connection_prompt()
        if self._quit_prompt is not None:
            self._quit_prompt.raise_()
            return
        if not (self._busy or self.runner.action_running):
            self._begin_quit()
            return

        dialog = QMessageBox(self)
        dialog.setWindowTitle("Quit TunnelHolder?")
        dialog.setTextFormat(_PLAIN)
        dialog.setText("A TunnelHolder action is still running.")
        cancel = dialog.addButton(
            "Cancel it and quit", QMessageBox.ButtonRole.DestructiveRole
        )
        keep = dialog.addButton("Keep running", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(keep)
        dialog.setEscapeButton(keep)
        self._quit_prompt = dialog

        def answered(_result: int) -> None:
            self._quit_prompt = None
            if dialog.clickedButton() is cancel:
                self._begin_quit()
            dialog.deleteLater()

        dialog.finished.connect(answered)
        dialog.open()

    def _begin_quit(self) -> None:
        self._quitting = True
        self.centralWidget().setEnabled(False)
        for action in QWidget.actions(self):
            action.setEnabled(False)
        for shortcut in self.findChildren(QShortcut):
            shortcut.setEnabled(False)
        try:
            self.poller.shutdown()
        except PermissionError as error:
            self._report_shutdown_denial(error)
        QTimer.singleShot(0, self, self._wait_for_shutdown)

    def _report_shutdown_denial(self, error: PermissionError) -> None:
        if error.errno != errno.EPERM:
            raise error
        message = f"Could not stop a TunnelHolder command ({error}). Waiting for exit."
        self.log.append(message)
        # A redirected stderr can block the Qt thread on a full pipe.
        with suppress(OSError, ValueError):
            if sys.stderr is not None and sys.stderr.isatty():
                print(message, file=sys.stderr)

    def _wait_for_shutdown(self) -> None:
        try:
            finished = self.runner.shutdown(grace=0)
        except PermissionError as error:
            self._report_shutdown_denial(error)
            finished = False
        if not finished:
            QTimer.singleShot(50, self, self._wait_for_shutdown)
            return
        self._shutdown_complete = True
        self.close()
        self.quit_finished.emit()
