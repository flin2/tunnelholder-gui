"""Report Qt desktop capabilities from an isolated process."""

import json

import PySide6
from PySide6.QtCore import qVersion
from PySide6.QtWidgets import QApplication, QSystemTrayIcon


def main() -> None:
    app = QApplication([])
    print(
        json.dumps(
            {
                "qt_version": qVersion(),
                "pyside_version": PySide6.__version__,
                "platform": app.platformName(),
                "tray": QSystemTrayIcon.isSystemTrayAvailable(),
                "tray_messages": QSystemTrayIcon.supportsMessages(),
            }
        )
    )


if __name__ == "__main__":
    main()
