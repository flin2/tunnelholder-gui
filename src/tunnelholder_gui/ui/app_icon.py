"""Render the TunnelHolder application icon for desktop and high-DPI displays."""

from importlib.resources import files

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

_SIZES = (16, 20, 22, 24, 32, 40, 44, 48, 64, 96, 128, 256, 512)


def make_ligature() -> QSvgRenderer:
    return QSvgRenderer(
        QByteArray(files(__package__).joinpath("ligature.svg").read_bytes())
    )


def make_app_icon() -> QIcon:
    """Build the application icon for windows and the macOS Dock."""
    mark = make_ligature()
    icon = QIcon()
    for size in _SIZES:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 128, size / 128)
        painter.setBrush(QColor("#F8FAFC"))
        painter.setPen(QPen(QColor("#D2DAE6"), 1.5))
        painter.drawRoundedRect(QRectF(12, 12, 104, 104), 26, 26)
        # Center the artwork within the tile using the visible bounds of the SVG.
        mark.render(painter, QRectF(14.5, 11.5, 104, 104))
        painter.end()
        icon.addPixmap(pixmap)
    return icon
