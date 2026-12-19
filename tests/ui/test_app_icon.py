import subprocess
import sys
from textwrap import dedent

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor

from tunnelholder_gui.ui.app_icon import make_app_icon


@pytest.mark.parametrize(("size", "dpr"), [(16, 1), (32, 1), (64, 1), (256, 2)])
def test_app_icon_renders_ligature_at_desktop_and_retina_sizes(qapp, size, dpr):
    icon = make_app_icon()
    edge = size * dpr
    assert QSize(edge, edge) in icon.availableSizes()

    pixmap = icon.pixmap(QSize(size, size), dpr)
    assert pixmap.size() == QSize(edge, edge)
    assert pixmap.devicePixelRatio() == dpr
    image = pixmap.toImage()

    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(edge // 2, 0).alpha() == 0
    assert image.pixelColor(edge // 2, 107 * edge // 128) == QColor("#F8FAFC")

    stem = image.pixelColor(53 * edge // 128, 55 * edge // 128)
    dot = image.pixelColor(78 * edge // 128, 88 * edge // 128)
    assert stem == QColor("#14213D")
    if size == 16:
        # At the smallest size the dot's edge blends with the tile.
        assert dot.alpha() == 255
        assert dot.red() - dot.green() > 25 and dot.blue() - dot.red() > 65
    else:
        assert dot == QColor("#8B5CF6")


def test_startup_inherits_application_icon_before_show():
    script = dedent(
        """
        from PySide6.QtCore import QTimer, Signal
        from PySide6.QtWidgets import QApplication, QDialog, QMainWindow

        from tunnelholder_gui import main as launch
        from tunnelholder_gui.ui import main

        class Window(QMainWindow):
            quit_finished = Signal()

            def __init__(self):
                icon = QApplication.windowIcon()
                assert not icon.isNull()
                expected = main.make_app_icon().pixmap(32).toImage()
                assert icon.pixmap(32).toImage() == expected
                super().__init__()
                assert self.windowIcon().cacheKey() == icon.cacheKey()
                dialog = QDialog(self)
                assert dialog.windowIcon().cacheKey() == icon.cacheKey()
                QTimer.singleShot(0, self.quit_finished.emit)

        main.DesktopWindow = Window
        raise SystemExit(launch([]))
        """
    )
    # Use the normal QApplication lifetime without replacing the session's qapp.
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr
