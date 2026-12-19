"""Run outside Qt with only the standard library while the tool is replaced."""

import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

PACKAGE = "tunnelholder-gui"
COMMANDS = {
    "uv": ("uv", "tool", "upgrade", PACKAGE),
    "pipx": ("pipx", "upgrade", PACKAGE),
}
FAILURE = "TUNNELHOLDER_GUI_UPDATE_FAILED"


def installer(prefix: Path) -> str | None:
    """Restrict automatic updates to ordinary, unsuffixed tool installs."""
    if prefix.name != PACKAGE:
        return None
    try:
        receipt = prefix / "uv-receipt.toml"
        if receipt.is_file():
            tool = tomllib.loads(receipt.read_text())["tool"]
            # uv can store version constraints separately from the requirement.
            if tool["requirements"] == [{"name": PACKAGE}] and not any(
                tool.get(key) for key in ("constraints", "overrides", "excludes")
            ):
                return "uv"
        elif prefix.parent.name == "venvs":
            metadata = json.loads((prefix / "pipx_metadata.json").read_text())
            main = metadata["main_package"]
            if (
                main["package"] == main["package_or_url"] == PACKAGE
                and not main.get("pinned")
                and not main.get("suffix")
            ):
                return "pipx"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def command(manager: str, prefix: Path) -> tuple[str, ...]:
    argv = COMMANDS[manager]
    if manager != "pipx":
        return argv
    try:
        metadata = json.loads((prefix / "pipx_metadata.json").read_text())
    except (OSError, ValueError):
        return argv
    # pipx upgrades just the named package unless dependencies are requested.
    if not isinstance(metadata, dict):
        return argv
    flag = (
        "--upgrade-package=tunnelholder"
        if metadata.get("backend") == "uv"
        else "--upgrade-strategy=eager"
    )
    return (*argv, f"--pip-args={flag}")


def executable(manager: str) -> str | None:
    path = shutil.which(manager)
    return path if path and os.path.isabs(path) else None


def start(manager: str, targets: dict[str, str]) -> subprocess.Popen:
    """Start before quitting so launch errors can be shown in the dialog."""
    return subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-S",
            __file__,
            str(os.getpid()),
            sys.executable,
            sys.prefix,
            manager,
            json.dumps(targets),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _run(argv: list[str], timeout: int, env: dict[str, str]) -> bool:
    try:
        return (
            subprocess.run(
                argv, env=env, stdin=subprocess.DEVNULL, timeout=timeout, check=False
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


_VERIFY = """
import json, sys
from importlib.metadata import version
from packaging.version import Version
from tunnelholder_gui.ui import main
for name, target in json.loads(sys.argv[1]).items():
    if Version(version(name)) < Version(target):
        sys.exit(1)
"""


def upgrade(python: str, prefix: Path, manager: str, targets: str) -> str | None:
    """Keep the tool manager scoped to the installation that requested this."""
    path = executable(manager)
    if not path or installer(prefix) != manager:
        return "installer"
    env = os.environ.copy()
    if manager == "uv":
        env["UV_TOOL_DIR"] = str(prefix.parent)
    else:
        env["PIPX_HOME"] = str(prefix.parent.parent)
    if not _run([path, *command(manager, prefix)[1:]], 600, env):
        return "install"
    if not _run([python, "-I", "-c", _VERIFY, targets], 30, env):
        return "version"
    if not _run([python, "-I", "-m", "tunnelholder_gui", "--check"], 90, env):
        return "check"
    return None


def _report_failure() -> None:
    message = (
        "TunnelHolder could not restart. Check the installation with th-gui --check "
        "or reinstall tunnelholder-gui with your original package manager."
    )
    if sys.platform == "darwin":
        _run(
            ["/usr/bin/osascript", "-e", f'display alert "{message}"'],
            120,
            os.environ.copy(),
        )
    elif shutil.which("zenity"):
        _run(["zenity", "--error", "--text", message], 120, os.environ.copy())
    else:
        _run(["notify-send", "TunnelHolder", message], 10, os.environ.copy())


def main() -> None:
    parent, python, root, manager, targets = sys.argv[1:]
    # EOF without approval (for example a crash) must never change packages.
    if sys.stdin.buffer.read(1) != b"1":
        return
    for _ in range(600):
        if os.getppid() != int(parent):
            break
        time.sleep(0.1)
    else:
        return

    failure = upgrade(python, Path(root), manager, targets)
    if failure:
        os.environ[FAILURE] = failure
        if not _run(
            [python, "-I", "-c", "from tunnelholder_gui.ui import main"],
            30,
            os.environ.copy(),
        ):
            _report_failure()
            return
    try:
        os.execv(python, [python, "-I", "-m", "tunnelholder_gui"])
    except OSError:
        _report_failure()


if __name__ == "__main__":
    main()
