"""Build and launch interactive terminal commands."""

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from threading import Thread

from . import commands

_LINUX_PREFIXES = {
    "x-terminal-emulator": ("x-terminal-emulator", "-e"),
    "gnome-terminal": ("gnome-terminal", "--"),
    "ptyxis": ("ptyxis", "--"),
    "konsole": ("konsole", "-e"),
    "xfce4-terminal": ("xfce4-terminal", "-x"),
    "xterm": ("xterm", "-e"),
}
# Catch Ctrl+C in the shell. Ignoring it would also disable it in the child.
_HOLD = (
    "trap ':' INT; "
    '"$@"; status=$?; '
    "printf '\\n[exit status %s] Press Enter to close this window.\\n' \"$status\"; "
    "read -r _"
)
_MAC_SCRIPTS = {
    "Terminal": (
        "on run argv",
        'tell application "Terminal"',
        "activate",
        "do script (item 1 of argv)",
        "end tell",
        "end run",
    ),
    "iTerm2": (
        "on run argv",
        'tell application "iTerm"',
        "activate",
        "set newWindow to (create window with default profile)",
        "tell current session of newWindow to write text (item 1 of argv)",
        "end tell",
        "end run",
    ),
}
_OSASCRIPT_TIMEOUT = 10
_LAUNCHER_STARTUP_TIMEOUT = 0.25


@dataclass(frozen=True)
class Terminal:
    name: str
    prefix: tuple[str, ...]
    script: tuple[str, ...] = ()


class HandoffUnavailable(Exception):
    """The terminal could not be launched. Text holds a copyable command."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


def terminal_command(
    invocation: commands.Invocation,
    config_path: str | os.PathLike[str],
    interpreter: str | os.PathLike[str] = sys.executable,
) -> list[str]:
    """Use the same configuration, interpreter and target as the GUI."""
    if invocation.name == "ssh":
        raise ValueError("Use ssh_command for an SSH handoff")
    path = os.fspath(config_path)
    if not os.path.isabs(path):
        raise ValueError("The TunnelHolder configuration path must be absolute")
    executable = os.fspath(interpreter)
    # env would parse an executable path containing "=" as another assignment.
    prefix = ["sh", "-c", 'exec "$@"', "th-gui"] if "=" in executable else []
    return [
        "env",
        f"TUNNELHOLDER_CONFIG={path}",
        "PYTHONSAFEPATH=1",
        *prefix,
        executable,
        "-m",
        "tunnelholder",
        *invocation.terminal_argv,
    ]


def ssh_command(alias: str) -> list[str]:
    """Build an SSH command using the shared alias validation."""
    return list(commands.ssh(alias).terminal_argv)


def choose(
    setting: str,
    custom: str = "",
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
) -> Terminal | None:
    """Find the requested terminal launcher on PATH."""
    if platform == "darwin":
        script = _MAC_SCRIPTS.get(setting)
        if script and (osascript := which("osascript")):
            return Terminal(setting, (osascript,), script)
        return None
    if platform != "linux":
        return None

    if setting == "auto":
        prefixes = _LINUX_PREFIXES.values()
    elif setting == "custom":
        try:
            prefixes = (shlex.split(custom),)
        except ValueError:
            return None
    else:
        prefixes = (_LINUX_PREFIXES.get(setting, ()),)
    for prefix in prefixes:
        if prefix and (executable := which(prefix[0])):
            return Terminal(prefix[0], (executable, *prefix[1:]))
    return None


def launch(command: Sequence[str], terminal: Terminal | None) -> None:
    """Start the terminal, or raise with the command to copy.

    Call from a worker thread because launchers can take time to report failure.
    """
    if terminal is None:
        raise HandoffUnavailable(shlex.join(command))

    options = {
        "start_new_session": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    try:
        if terminal.script:
            script = [argument for line in terminal.script for argument in ("-e", line)]
            subprocess.run(
                [*terminal.prefix, *script, shlex.join(command)],
                check=True,
                timeout=_OSASCRIPT_TIMEOUT,
                **options,
            )
        else:
            process = subprocess.Popen(
                [*terminal.prefix, "sh", "-c", _HOLD, "th-gui", *command],
                **options,
            )
            try:
                status = process.wait(timeout=_LAUNCHER_STARTUP_TIMEOUT)
            except subprocess.TimeoutExpired:
                # Reap the launcher after it exits while allowing it to outlive the GUI.
                Thread(target=process.wait, daemon=True).start()
            else:
                if status:
                    raise HandoffUnavailable(shlex.join(command))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise HandoffUnavailable(shlex.join(command)) from error
