"""Draw the tray icon and build its native quick menu."""

import sys
from collections import defaultdict
from collections.abc import Callable, Collection, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication, QMenu

from ..actions import Actions, buttons
from ..model import Overall, RowKey, Snapshot, TunnelKey
from .app_icon import make_ligature
from .controls import draw_state_mark

_STATES = {
    "mismatch": ("Holder version mismatch", "#c33346"),
    "degraded": ("Tunnel degraded", "#aa5900"),
    "holder-unreachable": ("Holder unreachable", None),
    "not-all-up": ("Some tunnels inactive", None),
    "all-up": ("All tunnels up", None),
    "no-tunnels": ("No tunnels configured", None),
    "stale": ("Status unavailable", "#aa5900"),
}
_SIZES = (16, 20, 22, 24, 32, 40, 44, 48, 64)
_MenuCommand = tuple[str, Callable[[], None], bool]
_Trigger = Callable[[RowKey, str, int], None]
_Enabled = Callable[[RowKey, str], bool]


def tooltip(status: Overall, *, stale: bool = False) -> str:
    label, _ = _STATES["stale" if stale else status.state]
    progress = " · Action in progress" if status.busy else ""
    return f"TunnelHolder · {label}{progress}"


def _points(*vertices: tuple[float, float]) -> QPolygonF:
    return QPolygonF([QPointF(x, y) for x, y in vertices])


def _draw_state(painter: QPainter, state: str) -> None:
    if state == "mismatch":
        painter.drawPolygon(
            _points(
                (7, 2), (15, 2), (20, 7), (20, 15), (15, 20), (7, 20), (2, 15), (2, 7)
            )
        )
    elif state == "degraded":
        painter.drawPolygon(_points((11, 1.5), (21, 19.5), (1, 19.5)))
    else:
        painter.drawRoundedRect(QRectF(2, 2, 18, 18), 3, 3)


def _draw_detail(painter: QPainter, state: str, mask: bool) -> None:
    if mask:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    pen = QPen(QColor("white"), 2.3)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if state == "mismatch":
        painter.drawLine(QPointF(8, 8), QPointF(14, 14))
        painter.drawLine(QPointF(14, 8), QPointF(8, 14))
    else:
        painter.drawLine(QPointF(11, 8), QPointF(11, 12))
        painter.drawPoint(QPointF(11, 15.5))


def _draw_busy(painter: QPainter, mask: bool) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.GlobalColor.black)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    painter.drawEllipse(QRectF(12, 12, 12, 12))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.setBrush(QColor("black" if mask else "#4768dc"))
    painter.drawEllipse(QRectF(13.5, 13.5, 9, 9))
    if mask:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    pen = QPen(QColor("white"), 1.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline(_points((18, 15.75), (18, 18.25), (19.75, 18.25)))


def make_icon(
    status: Overall, *, mask: bool | None = None, stale: bool = False
) -> QIcon:
    """Render the state at tray and high-DPI sizes with an optional alpha mask."""
    if mask is None:
        mask = sys.platform == "darwin"
    state = "stale" if stale else status.state
    _, color = _STATES[state]
    mark = make_ligature() if color is None else None
    icon = QIcon()
    for size in _SIZES:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 24, size / 24)
        if mark is not None:
            mark.render(painter, QRectF(0, 0, 24, 24))
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceIn
            )
            ink = (
                QColor("black") if mask else QApplication.palette().windowText().color()
            )
            painter.fillRect(QRectF(0, 0, 24, 24), ink)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("black" if mask else color))
            _draw_state(painter, state)
            _draw_detail(painter, state, mask)
        if status.busy:
            _draw_busy(painter, mask)
        painter.end()
        icon.addPixmap(pixmap)
    icon.setIsMask(mask)
    return icon


# Construct actions explicitly so PySide releases their wrappers on deletion.
def _separator(menu: QMenu) -> None:
    action = QAction(menu)
    action.setSeparator(True)
    menu.addAction(action)


def _item(
    menu: QMenu,
    text: str,
    call: Callable[[], None] | None = None,
    *,
    enabled: bool = True,
    checked: bool | None = None,
) -> QAction:
    action = QAction(text.replace("&", "&&"), menu)
    action.setMenuRole(QAction.MenuRole.NoRole)
    action.setEnabled(enabled and call is not None)
    # Cocoa substitutes a checkmark for the image on checkable rows.
    # The status symbol already distinguishes up from down.
    if checked is not None and QApplication.platformName() != "cocoa":
        action.setCheckable(True)
        action.setChecked(checked)
    if call is not None:

        def activate() -> None:
            # A signal already queued for a replaced item must also be inert.
            if action in menu.actions() and action.isEnabled():
                if action.isCheckable():
                    action.setChecked(checked)
                call()

        action.triggered.connect(activate)
    menu.addAction(action)
    return action


def build_menu(
    snapshot: Snapshot | None,
    actions: Actions,
    *,
    menu: QMenu | None = None,
    trigger: _Trigger | None = None,
    enabled: _Enabled,
    footer: Sequence[_MenuCommand] = (),
    interlock: str = "",
    stale: bool = False,
    busy_keys: Collection[RowKey] = (),
) -> QMenu:
    """Populate a context menu with commands bound to the displayed observation."""
    if menu is None:
        menu = QMenu()
    # A release after a refresh must not activate a new item under the pointer.
    if menu.isVisible():
        menu.close()
    for previous in menu.actions():
        previous.setEnabled(False)
        menu.removeAction(previous)
        previous.deleteLater()

    if interlock or snapshot is None:
        _item(menu, interlock or "Waiting for status")

    if snapshot is not None or busy_keys:
        if interlock:
            _separator(menu)
        _add_rows(
            menu,
            snapshot,
            actions,
            trigger,
            enabled,
            busy_keys,
            stale,
        )

    if footer:
        _separator(menu)
        for label, call, available in footer:
            _item(menu, label, call, enabled=available)
    return menu


def _mark(action: QAction, symbol: str, menu: QMenu) -> None:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(2)
    with QPainter(pixmap) as painter:
        if symbol in ("start", "stop"):
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(menu.palette().windowText())
            if symbol == "stop":
                painter.drawRoundedRect(QRectF(3, 3, 10, 10), 1.5, 1.5)
            else:
                painter.drawPolygon(_points((4, 2), (14, 8), (4, 14)))
        else:
            draw_state_mark(painter, symbol, menu.palette())
    action.setIcon(QIcon(pixmap))
    action.setIconVisibleInMenu(True)


def _add_rows(
    menu: QMenu,
    snapshot: Snapshot | None,
    actions: Actions,
    trigger: _Trigger | None,
    enabled: _Enabled,
    busy_keys: Collection[RowKey],
    stale: bool,
) -> None:
    cocoa = QApplication.platformName() == "cocoa"

    def row_label(name: str, state: str) -> str:
        # Keep ambiguous warnings explicit and flag stale observations.
        if cocoa and state in {"running", "stopped", "up", "down"}:
            label = name
        else:
            label = f"{name} — {state.capitalize()}"
        return label + (" (last known)" if stale else "")

    controls = buttons(snapshot) if snapshot else {}
    holders = snapshot.holders if snapshot else {}
    tunnels: dict[str, list[tuple[TunnelKey, str]]] = defaultdict(list)
    if snapshot:
        for tunnel in snapshot.tunnels.values():
            tunnels[tunnel.holder].append((tunnel.key, tunnel.state))
    departed_holders = []
    for key in sorted(set(busy_keys).difference(controls)):
        if key[0] == "tunnel":
            tunnels[key[2]].append((key, "unavailable"))
        elif key[0] == "holder":
            departed_holders.append(key[1])

    def row_action(
        text: str, key: RowKey, operation: str, *, checked: bool | None = None
    ) -> QAction:
        can_run = (
            actions.cancellable(key)
            if operation == "cancel"
            else enabled(key, operation)
        )

        def dispatch() -> None:
            if trigger is not None:
                # Only Cancel survives a missing snapshot. It ignores the generation.
                trigger(key, operation, snapshot.generation if snapshot else 0)

        action = _item(
            menu,
            text,
            dispatch if trigger is not None else None,
            enabled=can_run,
            checked=checked,
        )
        action.setData((key, operation))
        if operation != "cancel":
            action.setProperty("stale", stale)
        return action

    holder_names = dict.fromkeys((*holders, *tunnels, *departed_holders))
    for index, name in enumerate(holder_names):
        if index:
            _separator(menu)
        holder = holders.get(name)
        state = holder.state if holder is not None else "unavailable"
        holder_key = ("holder", name)
        busy = actions.busy(holder_key)
        progress = " · Action in progress" if busy else ""
        title = _item(menu, row_label(name, state) + progress)
        _mark(title, holder.state if holder else "unknown", menu)
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        if busy and actions.cancellable(holder_key):
            row_action(f"Cancel {name}", holder_key, "cancel")
        elif not busy and holder is not None:
            for control in controls[holder_key].buttons:
                if control.id in ("start", "stop"):
                    command = row_action(
                        f"{control.label} {name}", holder_key, control.id
                    )
                    _mark(command, control.id, menu)

        for key, state in tunnels.get(name, ()):
            label = row_label(key[1], state)
            if actions.busy(key):
                _mark(_item(menu, f"{label} · Action in progress"), state, menu)
                if actions.cancellable(key):
                    row_action(f"Cancel {key[1]}", key, "cancel")
                continue
            row = controls.get(key)
            if row is None:
                continue
            for control in row.buttons:
                if control.id in ("up", "down"):
                    if stale:
                        entry = row_action(
                            f"{label} · {control.label}", key, control.id
                        )
                    else:
                        entry = row_action(
                            label, key, control.id, checked=control.id == "down"
                        )
                    break
            else:
                note = f" · {row.note}" if row.note else ""
                entry = _item(menu, f"{label}{note}")
            _mark(entry, state, menu)
    if snapshot and not snapshot.tunnels:
        _item(menu, "No tunnels in last status" if stale else "No tunnels configured")
