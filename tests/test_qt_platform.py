import os
import subprocess
import sys


def test_offscreen_qt_platform():
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from PySide6.QtCore import QCoreApplication; app = QCoreApplication([])",
        ],
        check=True,
    )
