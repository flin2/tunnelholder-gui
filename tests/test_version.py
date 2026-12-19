import subprocess
import sys
from pathlib import Path

import pytest

from tunnelholder_gui import __version__


@pytest.mark.parametrize(
    "command",
    [
        [sys.executable, "-m", "tunnelholder_gui"],
        [str(Path(sys.executable).with_name("th-gui"))],
    ],
    ids=["module", "script"],
)
def test_version(command):
    result = subprocess.run(
        [*command, "--version"], capture_output=True, text=True, check=True
    )
    assert result.stdout == f"tunnelholder-gui {__version__}\n"


def test_import_does_not_load_qt():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import tunnelholder_gui; assert 'PySide6' not in sys.modules",
        ],
        check=True,
    )
