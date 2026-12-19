"""Use the installed framework Python with a Dock name of its own."""

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def run_in_bundle() -> int | None:
    """Launch only the opt-in Dock session. Leave other Python hosts alone."""
    from Foundation import NSBundle

    host = NSBundle.mainBundle()
    if host.bundlePath() is None or Path(host.bundlePath()).name != "Python.app":
        return None

    # The Dock reads the bundle on disk even if NSProcessInfo has a new name.
    # Keep the original venv executable for CLI calls and terminal handoffs.
    try:
        with TemporaryDirectory(prefix="tunnelholder-") as root:
            launcher = make_launcher(Path(root), host.executablePath(), menu=False)
            return subprocess.run(
                [sys.executable, "-I", "-m", "tunnelholder_gui"],
                executable=launcher,
                env={**os.environ, "__PYVENV_LAUNCHER__": sys.executable},
                check=False,
            ).returncode
    except OSError:
        print("Could not prepare the Dock launcher. Using Python.", file=sys.stderr)
        return None


def make_launcher(root: Path, source: str, *, menu: bool) -> Path:
    """Give the GUI and its accessory distinct identities on macOS."""
    name = "TunnelHolder Menu" if menu else "TunnelHolder"
    contents = root / (name + ".app") / "Contents"
    launcher = contents / "MacOS" / name
    launcher.parent.mkdir(parents=True)
    shutil.copy2(source, launcher)
    (contents / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleExecutable": name,
                "CFBundleName": name,
                "CFBundleDisplayName": name,
                "CFBundleIdentifier": "org.tunnelholder.menu"
                if menu
                else "org.tunnelholder.gui",
                "CFBundlePackageType": "APPL",
                "LSUIElement": menu,
            }
        )
    )
    return launcher
