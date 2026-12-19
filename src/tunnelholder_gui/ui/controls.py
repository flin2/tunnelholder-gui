"""Compact controls shared by the dashboard rows and configuration footer."""

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QIcon,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


def _blend(background: QColor, foreground: QColor, fraction: float) -> QColor:
    return QColor.fromRgbF(
        background.redF() * (1 - fraction) + foreground.redF() * fraction,
        background.greenF() * (1 - fraction) + foreground.greenF() * fraction,
        background.blueF() * (1 - fraction) + foreground.blueF() * fraction,
    )


def _dark(palette: QPalette) -> bool:
    return palette.color(QPalette.ColorRole.Base).lightness() < 128


def _accent(palette: QPalette) -> QColor:
    return QColor("#65d2d4" if _dark(palette) else "#006b72")


def _pen(color: QColor, width: float) -> QPen:
    pen = QPen(color)
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


def draw_state_mark(painter: QPainter, state: str, palette: QPalette) -> None:
    """Draw the common 16-point status symbol for rows and menus."""
    dark = _dark(palette)
    positive = state in {"up", "running", "open", "authorized"}
    warning = state in {"degraded", "mismatch", "unreachable", "missing"}
    unknown = state in {"unknown", "unavailable"}
    if positive:
        color = QColor("#69d8a7" if dark else "#007954")
    elif warning:
        color = QColor("#f4bb70" if dark else "#9b5200")
    else:
        color = palette.color(QPalette.ColorRole.WindowText)

    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(_pen(color, 1.25))
    if warning:
        painter.drawPolygon(QPolygonF([QPointF(8, 2), QPointF(15, 14), QPointF(1, 14)]))
        painter.drawLine(QPointF(8, 6), QPointF(8, 9))
        painter.drawPoint(QPointF(8, 11.5))
    else:
        painter.drawEllipse(QRectF(2, 2, 12, 12))
        if positive:
            painter.drawPolyline(
                QPolygonF([QPointF(5, 8), QPointF(7, 10), QPointF(11, 6)])
            )
        elif unknown:
            painter.drawText(QRectF(0, 0, 16, 16), Qt.AlignmentFlag.AlignCenter, "?")
        else:
            painter.drawLine(QPointF(5, 8), QPointF(11, 8))


class InfoButton(QPushButton):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("rowInfo")
        self.setAutoDefault(False)
        self.setFixedSize(24, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._set_icon()

    def _set_icon(self) -> None:
        palette = self.window().palette()
        base = palette.color(QPalette.ColorRole.Base)
        slate = QColor("#aabccd" if _dark(palette) else "#43566b")
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            painter.scale(2, 2)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(_pen(_blend(base, slate, 0.89), 1.2))
            painter.drawEllipse(QRectF(1.75, 1.75, 12.5, 12.5))
            painter.drawPoint(QPointF(8, 5))
            painter.drawLine(QPointF(8, 7.5), QPointF(8, 11.25))
        pixmap.setDevicePixelRatio(2)
        self.setIcon(QIcon(pixmap))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self._set_icon()


class ConfigLink(QPushButton):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._filename = ""
        self.setObjectName("configFilename")
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMaximumWidth(248)

    def set_filename(self, filename: str) -> None:
        if filename != self._filename:
            self._filename = filename
            self.setAccessibleName(f"Configuration file {filename}")
            self._elide()
            self.updateGeometry()

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setWidth(
            min(
                self.maximumWidth(),
                self.fontMetrics().horizontalAdvance(self._filename) + 24,
            )
        )
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(min(90, self.sizeHint().width()))
        return hint

    def _elide(self) -> None:
        width = max(self.width(), self.minimumSizeHint().width()) - 18
        name = self.fontMetrics().elidedText(
            self._filename, Qt.TextElideMode.ElideMiddle, width
        )
        self.setText(name.replace("&", "&&"))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "_filename"):
            self._elide()


class Popover(QFrame):
    """Display selectable plain text anchored to a button."""

    def __init__(
        self, anchor: QPushButton, title: str, text_name: str, *, path: bool = False
    ) -> None:
        super().__init__(
            anchor, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
        )
        self.setObjectName("anchoredPopup")
        self.setAccessibleName(title)
        self._anchor = anchor
        self._path = path
        anchor.installEventFilter(self)
        anchor.window().installEventFilter(self)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(13, 10, 13, 11)
        self.body.setSpacing(7)
        self.header = QHBoxLayout()
        self.body.addLayout(self.header)
        heading = QLabel(title, self)
        heading.setObjectName("noticeTitle")
        heading.setTextFormat(Qt.TextFormat.PlainText)
        self.header.addWidget(heading, 1)
        self.text = QTextEdit(self)
        self.text.setObjectName("popupText")
        self.text.setAccessibleName(text_name)
        self.text.setReadOnly(True)
        self.text.setAcceptRichText(False)
        if path:
            self.text.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            self.text.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        else:
            self.text.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            self.text.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )
        self.text.setFrameShape(QFrame.Shape.NoFrame)
        self.text.document().setDocumentMargin(1)
        self.body.addWidget(self.text)

    def present(self, text: str) -> None:
        if self.isVisible():
            self.dismiss()
            return
        screen = self._anchor.screen().availableGeometry()
        width = min(max(320, self.body.minimumSize().width()), screen.width())
        self.text.setPlainText(text)
        if self._path:
            metrics = self.text.fontMetrics()
            natural = metrics.horizontalAdvance(text) + 42
            width = max(width, min(natural, 720, screen.width()))
            height = metrics.height() + 6
            if natural > width:
                height += self.text.horizontalScrollBar().sizeHint().height()
        else:
            document = self.text.document().clone()
            document.setTextWidth(width - 27)
            height = min(136, round(document.size().height()) + 3)
        self.text.setFixedHeight(height)
        self.body.invalidate()
        self.resize(width, self.sizeHint().height())
        anchor = self._anchor.mapToGlobal(QPoint())
        below = anchor.y() + self._anchor.height() + 4
        above = anchor.y() - self.height() - 4
        fits_above = above >= screen.top()
        fits_below = below + self.height() <= screen.bottom() + 1
        y = above if fits_above and (self._path or not fits_below) else below
        self.move(
            max(screen.left(), min(anchor.x(), screen.right() - self.width() + 1)),
            max(screen.top(), min(y, screen.bottom() - self.height() + 1)),
        )
        self.show()
        self.text.setFocus(Qt.FocusReason.PopupFocusReason)

    def dismiss(self) -> None:
        if self.isVisible():
            self.hide()
            if self._anchor.isVisible() and self._anchor.isEnabled():
                self._anchor.setFocus(Qt.FocusReason.PopupFocusReason)

    def eventFilter(self, watched, event) -> bool:
        if watched in (self._anchor, self._anchor.window()) and event.type() in (
            QEvent.Type.Hide,
            QEvent.Type.Move,
            QEvent.Type.Resize,
        ):
            self.hide()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)


class LayoutSwitch(QWidget):
    """Two accessible choices over a track with a single moving thumb."""

    changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("layoutSwitch")
        self.setAccessibleName("Tunnel layout")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        options = QHBoxLayout(self)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(0)
        self._choices = QButtonGroup(self)
        for index, text in enumerate(("Holder", "List")):
            button = QPushButton(text, self)
            button.setObjectName("layoutMode")
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.installEventFilter(self)
            self._choices.addButton(button, index)
            options.addWidget(button, 1)
        self.by_holder = self._choices.button(0)
        self.by_holder.setChecked(True)
        self._position = 0.0
        self._press_x: float | None = None
        self._dragging = False
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._move_thumb)
        self._choices.idToggled.connect(self._checked)

    def sizeHint(self) -> QSize:
        sizes = [button.sizeHint() for button in self._choices.buttons()]
        return QSize(
            2 * max(size.width() for size in sizes),
            max(size.height() for size in sizes),
        )

    def _move_thumb(self, position: float) -> None:
        self._position = position
        self.update()

    def _settle(self) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._position)
        self._animation.setEndValue(float(self._choices.checkedId()))
        self._animation.start()

    def _checked(self, _index: int, checked: bool) -> None:
        if checked:
            self._settle()
            self.changed.emit()

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.KeyPress:
            index = {
                Qt.Key.Key_Left: 0,
                Qt.Key.Key_Home: 0,
                Qt.Key.Key_Right: 1,
                Qt.Key.Key_End: 1,
            }.get(event.key())
            if index is not None:
                target = self._choices.button(index)
                target.setFocus(Qt.FocusReason.OtherFocusReason)
                target.click()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                watched.click()
                return True
        if (
            kind == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._press_x = watched.x() + event.position().x()
        elif kind == QEvent.Type.MouseMove and self._press_x is not None:
            x = watched.x() + event.position().x()
            if (
                self._dragging
                or abs(x - self._press_x) >= QApplication.startDragDistance()
            ):
                self._dragging = True
                self._animation.stop()
                self._move_thumb(max(0.0, min(1.0, x / (self.width() / 2) - 0.5)))
                return True
        elif (
            kind == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._press_x = None
            if self._dragging:
                self._dragging = False
                watched.setDown(False)
                index = int(watched.x() + event.position().x() >= self.width() / 2)
                target = self._choices.button(index)
                target.setFocus(Qt.FocusReason.MouseFocusReason)
                target.click()
                self._settle()
                return True
        return super().eventFilter(watched, event)

    def paintEvent(self, _event) -> None:
        palette = self.palette()
        base = palette.color(QPalette.ColorRole.Base)
        text = palette.color(QPalette.ColorRole.Text)
        accent = _accent(palette)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(_pen(_blend(base, text, 0.18), 1))
            painter.setBrush(_blend(base, text, 0.06))
            painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
            thumb = track.adjusted(2.5, 2.5, -track.width() / 2 - 2.5, -2.5)
            thumb.translate(self._position * track.width() / 2, 0)
            painter.setPen(_pen(_blend(base, accent, 0.36), 1))
            painter.setBrush(base)
            painter.drawRoundedRect(thumb, thumb.height() / 2, thumb.height() / 2)
