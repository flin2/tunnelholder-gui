"""Check the desktop and CLI installation without starting the GUI."""

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from . import commands, contract

_TIMEOUT = 20
_INSTALL_URL = "https://github.com/flin2/tunnelholder-gui/blob/main/docs/install.md"


def _show_stderr(stderr: str | bytes | None) -> None:
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    if stderr:
        for line in stderr.strip().splitlines()[-8:]:
            print(f"  {line}")


def _run(
    label: str, argv: Sequence[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str] | None:
    try:
        result = subprocess.run(
            argv,
            env=dict(os.environ if env is None else env, PYTHONSAFEPATH="1"),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
            timeout=_TIMEOUT,
        )
    except OSError as error:
        print(f"{label}: could not start ({error})")
        return None
    except subprocess.TimeoutExpired as error:
        print(f"{label}: timed out after {_TIMEOUT} seconds")
        _show_stderr(error.stderr)
        return None
    if result.returncode:
        if result.returncode < 0:
            print(f"{label}: stopped by signal {-result.returncode}")
        elif "No module named tunnelholder" in result.stderr:
            print(f"{label}: install tunnelholder in the GUI's Python environment")
        else:
            print(f"{label}: exited with status {result.returncode}")
        _show_stderr(result.stderr)
    return result


def _report_qt() -> bool:
    result = _run("Qt probe", [sys.executable, "-m", "tunnelholder_gui._probe"])
    if result is None or result.returncode:
        return False
    try:
        data = json.loads(result.stdout)
    except (ValueError, RecursionError):
        data = None
    if (
        not isinstance(data, dict)
        or not all(
            isinstance(data.get(key), str) and data[key]
            for key in ("qt_version", "pyside_version", "platform")
        )
        or not all(isinstance(data.get(key), bool) for key in ("tray", "tray_messages"))
    ):
        print("Qt probe: returned an invalid result")
        return False

    print(f"Qt: {data['qt_version']}")
    print(f"PySide6: {data['pyside_version']}")
    print(f"Platform plugin: {data['platform']}")
    if data["tray"]:
        print("System tray: available")
        messages = (
            "tray messages" if data["tray_messages"] else "tray messages unsupported"
        )
    else:
        print("System tray: none: the GUI runs as a window only")
        messages = "none without a tray"
    print(f"Notifications: {messages}")
    return True


def _report_terminal() -> None:
    try:
        from .ui.settings import configure_settings_names, read_settings
    except ImportError as error:
        print(f"Terminal: could not read Qt settings ({error})")
        return
    configure_settings_names()
    terminal = read_settings().choose_terminal()
    print(f"Terminal: {terminal.name if terminal is not None else 'none found'}")


def _report_version(program: list[str], env: dict[str, str]) -> bool:
    result = _run("TunnelHolder version", [*program, "--version"], env)
    if result is None or result.returncode:
        return False
    name, _, version = result.stdout.strip().partition(" ")
    if name != "tunnelholder" or not version:
        print("TunnelHolder version: could not read the version from --version")
        return False
    supported = ".".join(map(str, contract.SUPPORTED_MINOR))
    match = contract._VERSION.fullmatch(version)
    if not match or match[1] != supported:
        print(
            f"TunnelHolder version: {version!r} (unsupported, expected {supported}.x)"
        )
        print("Install matching versions of tunnelholder and tunnelholder-gui.")
        return False
    print(f"TunnelHolder version: {version} (supported)")
    return True


def _report_config(program: list[str], env: dict[str, str]) -> None:
    argv = commands.config_path().gui_argv
    result = _run("Configuration", [*program, *argv], env)
    if result is None:
        return
    envelope = contract.parse(result.stdout, result.returncode)
    if isinstance(envelope, contract.Refusal):
        if not result.returncode or envelope.failure != "no-envelope":
            print(f"Configuration: {envelope.message}")
        return
    if result.returncode:
        if envelope["command"] == "config path":
            for problem in envelope["problems"]:
                print(f"  {problem['message']}")
                if problem["fix"]:
                    print(f"  {problem['fix']}")
        return
    path = envelope["data"].get("path")
    exists = envelope["data"].get("exists")
    if (
        envelope["command"] != "config path"
        or not isinstance(path, str)
        or "\0" in path
        or not Path(path).is_absolute()
        or not isinstance(exists, bool)
    ):
        print("Configuration: TunnelHolder returned an invalid configuration path")
        return
    print(f"Configuration: {path} ({'exists' if exists else 'missing'})")


def main(argv: Sequence[str] | None = None) -> int:
    """Print the setup report and return its exit status."""
    qt_ok = _report_qt()
    if not qt_ok and sys.platform == "linux":
        print(
            "Qt's X11 platform plugin needs system libraries such as libxcb-cursor0. "
            f"See {_INSTALL_URL}"
        )
    _report_terminal()

    program = [sys.executable, "-m", "tunnelholder"]
    env = dict(os.environ, SSH_ASKPASS_REQUIRE="never")
    cli_ok = _report_version(program, env)
    _report_config(program, env)
    return 0 if qt_ok and cli_ok else 1
