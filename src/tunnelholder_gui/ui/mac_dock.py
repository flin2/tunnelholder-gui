"""Use the installed Python with a Dock name of its own."""

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

_BUNDLED = "_TUNNELHOLDER_GUI_BUNDLED"


def run_in_bundle() -> int | None:
    """Give unbundled and framework Python a name. Leave other apps alone."""
    # The child may still have no bundle path. Never spawn a second copy.
    if os.environ.pop(_BUNDLED, None) == "1":
        return None

    from Foundation import NSBundle

    host = NSBundle.mainBundle()
    bundle = Path(host.bundlePath() or "")
    source = host.executablePath()
    if not source or (bundle.suffix == ".app" and bundle.name != "Python.app"):
        return None

    # The Dock reads the bundle on disk even if NSProcessInfo has a new name.
    # Keep the original venv executable for CLI calls and terminal handoffs.
    try:
        with TemporaryDirectory(prefix="tunnelholder-") as root:
            launcher = make_launcher(Path(root), source, menu=False)
            return subprocess.run(
                [sys.executable, "-I", "-m", "tunnelholder_gui"],
                executable=launcher,
                env={
                    **os.environ,
                    "__PYVENV_LAUNCHER__": sys.executable,
                    _BUNDLED: "1",
                },
                check=False,
            ).returncode
    except OSError:
        print("Could not prepare the Dock launcher. Using Python.", file=sys.stderr)
        return None


def make_launcher(root: Path, source: str | None, *, menu: bool) -> Path:
    """Give the GUI and its accessory distinct identities on macOS."""
    if not source:
        raise OSError("macOS could not locate the Python executable")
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


def install_app() -> Path:
    """Install a Finder launcher without relying on a login shell or its PATH."""
    from Foundation import NSBundle
    from PySide6.QtGui import QGuiApplication

    from .app_icon import make_app_icon

    applications = Path.home() / "Applications"
    applications.mkdir(exist_ok=True)
    target = applications / "TunnelHolder.app"
    if target.is_symlink() or target.exists():
        raise FileExistsError(f"Move the existing {target} aside first")

    with TemporaryDirectory(dir=applications) as root:
        binary = make_launcher(
            Path(root), NSBundle.mainBundle().executablePath(), menu=False
        )
        contents = binary.parents[1]
        # Launch Services supplies no interpreter arguments. Replace the shell
        # in place so AppKit receives reopen events on the original process.
        entry = binary.with_name("Launch")
        entry.write_text(
            "#!/bin/sh\n"
            'export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"\n'
            f"export __PYVENV_LAUNCHER__={shlex.quote(sys.executable)}\n"
            f"export {_BUNDLED}=1\n"
            'exec "${0%/*}/TunnelHolder" -I -m tunnelholder_gui\n'
        )
        entry.chmod(0o755)
        resources = contents / "Resources"
        resources.mkdir()
        _app = QGuiApplication.instance() or QGuiApplication(
            ["th-gui", "-platform", "offscreen"]
        )
        artwork = make_app_icon()
        icon = resources / "TunnelHolder.icns"
        if not artwork.pixmap(512).save(str(icon)):
            raise OSError("Could not render the app icon")
        plist = contents / "Info.plist"
        info = plistlib.loads(plist.read_bytes())
        info.update(CFBundleExecutable=entry.name, CFBundleIconFile=icon.name)
        plist.write_bytes(plistlib.dumps(info))
        contents.parent.rename(target)
    return target
