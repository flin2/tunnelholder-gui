import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from tunnelholder_gui import commands, handoff

_STANDIN = Path(__file__).resolve().parent / "standins" / "handoff.py"
_LINUX_TERMINALS = [
    ("x-terminal-emulator", "-e"),
    ("gnome-terminal", "--"),
    ("ptyxis", "--"),
    ("konsole", "-e"),
    ("xfce4-terminal", "-x"),
    ("xterm", "-e"),
]
_HOLD = (
    "trap ':' INT; "
    '"$@"; status=$?; '
    "printf '\\n[exit status %s] Press Enter to close this window.\\n' \"$status\"; "
    "read -r _"
)
_INTERPRETER_ARGV = ["-m", "tunnelholder", "tunnel", "up", "campus", "--on", "office"]
_MAC_SCRIPTS = [
    (
        "Terminal",
        [
            "on run argv",
            'tell application "Terminal"',
            "activate",
            "do script (item 1 of argv)",
            "end tell",
            "end run",
        ],
    ),
    (
        "iTerm2",
        [
            "on run argv",
            'tell application "iTerm"',
            "activate",
            "set newWindow to (create window with default profile)",
            "tell current session of newWindow to write text (item 1 of argv)",
            "end tell",
            "end run",
        ],
    ),
]


@pytest.fixture
def standins(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    for name in ("sh", "env"):
        program = shutil.which(name)
        assert program is not None
        (bin_dir / name).symlink_to(program)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HANDOFF_LOG_DIR", str(log_dir))
    monkeypatch.delenv("SSH_ASKPASS_REQUIRE", raising=False)
    monkeypatch.setenv("PYTHONSAFEPATH", "")
    monkeypatch.delenv("HANDOFF_OSASCRIPT_MODE", raising=False)

    def install(name, role=None):
        wrapper = bin_dir / name
        argv = shlex.join([sys.executable, str(_STANDIN), role or name])
        wrapper.write_text(f'#!/bin/sh\nexec {argv} "$@"\n', encoding="utf-8")
        wrapper.chmod(0o700)
        return wrapper

    def read_log(name):
        log = log_dir / f"{name}.json"
        _wait_until(log.exists, f"{name} did not log its arguments")
        return json.loads(log.read_text(encoding="utf-8"))

    return install, read_log


@pytest.fixture
def terminal_command(standins, tmp_path):
    install, _ = standins
    interpreter = install("""alice's "lab" $python=3.11""", "interpreter")
    config = tmp_path / """alice's "lab" $config.toml"""
    command = handoff.terminal_command(
        commands.tunnel_up("campus", "office"), config, interpreter
    )
    return command, str(config)


def _wait_until(predicate, message):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail(message)


def _assert_reaped(pid):
    def reaped():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    _wait_until(reaped, f"Terminal launcher {pid} was not reaped")


@pytest.mark.parametrize(
    ("invocation", "arguments"),
    [
        (
            commands.tunnel_up("campus", "office"),
            ["tunnel", "up", "campus", "--on", "office"],
        ),
        (
            commands.tunnel_down("campus", "vm"),
            ["tunnel", "down", "campus", "--on", "vm"],
        ),
        (commands.key_unlock("alice"), ["key", "unlock", "alice"]),
    ],
)
def test_build_terminal_command(invocation, arguments, tmp_path):
    config = tmp_path / "config.toml"
    prefix = ["sh", "-c", 'exec "$@"', "th-gui"] if "=" in sys.executable else []
    assert handoff.terminal_command(invocation, config) == [
        "env",
        f"TUNNELHOLDER_CONFIG={config}",
        "PYTHONSAFEPATH=1",
        *prefix,
        sys.executable,
        "-m",
        "tunnelholder",
        *arguments,
    ]


def test_relative_config_is_refused():
    with pytest.raises(ValueError, match="configuration path must be absolute"):
        handoff.terminal_command(commands.key_unlock("alice"), "config.toml")


def test_ssh_command_uses_checked_alias():
    assert handoff.ssh_command("cluster-vm2") == ["ssh", "--", "cluster-vm2"]
    with pytest.raises(ValueError, match="Invalid TunnelHolder name"):
        handoff.ssh_command("-office")


def test_ssh_launch_reaches_standin(standins):
    install, read_log = standins
    install("xterm")
    install("ssh")
    terminal = handoff.choose("xterm", platform="linux")
    assert terminal is not None
    handoff.launch(handoff.ssh_command("office"), terminal)

    assert read_log("ssh")["argv"] == ["--", "office"]
    _assert_reaped(read_log("xterm")["pid"])


@pytest.mark.parametrize(("name", "separator"), _LINUX_TERMINALS)
def test_linux_launch(standins, terminal_command, name, separator):
    install, read_log = standins
    executable = install(name)
    command, config = terminal_command

    terminal = handoff.choose(name, platform="linux")
    assert terminal is not None
    assert terminal.prefix == (str(executable), separator)
    handoff.launch(command, terminal)

    launch = read_log(name)
    assert launch["argv"] == [separator, "sh", "-c", _HOLD, "th-gui", *command]
    assert launch["sid"] == launch["pgid"] == launch["pid"]
    assert launch["sid"] != os.getsid(0)
    assert launch["null_stdio"] == [True, True, True]

    result = read_log("interpreter")
    assert result["argv"] == _INTERPRETER_ARGV
    assert result["config"] == config
    assert result["askpass"] is None
    _assert_reaped(launch["pid"])


def test_linux_hold_after_ctrl_c(tmp_path):
    child = """
import signal
try:
    print("ready", flush=True)
    signal.pause()
except KeyboardInterrupt:
    raise SystemExit(1)
"""
    prompt = b"[exit status 1] Press Enter"
    output = tmp_path / "output"
    with (
        output.open("wb") as stream,
        subprocess.Popen(
            ["sh", "-c", handoff._HOLD, "th-gui", sys.executable, "-c", child],
            start_new_session=True,
            stdin=subprocess.PIPE,
            stdout=stream,
        ) as shell,
    ):
        try:
            _wait_until(lambda: b"ready" in output.read_bytes(), "Child did not start")
            os.killpg(shell.pid, signal.SIGINT)
            _wait_until(
                lambda: shell.poll() is not None or prompt in output.read_bytes(),
                "No prompt after Ctrl+C",
            )
            assert prompt in output.read_bytes()
            with pytest.raises(subprocess.TimeoutExpired):
                shell.wait(timeout=0.1)
            shell.communicate(input=b"\n", timeout=8)
            assert shell.returncode == 0
        finally:
            if shell.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(shell.pid, signal.SIGKILL)


def test_linux_auto_uses_order_on_path(standins):
    install, _ = standins
    install("xterm")
    gnome = install("gnome-terminal")
    terminal = handoff.choose("auto", platform="linux")
    assert terminal is not None
    assert terminal.name == "gnome-terminal"

    gnome.unlink()
    terminal = handoff.choose("auto", platform="linux")
    assert terminal is not None
    assert terminal.name == "xterm"


def test_custom_prefix_preserves_arguments_and_user_environment(
    standins, terminal_command, monkeypatch
):
    install, read_log = standins
    executable = install("lab terminal", "custom")
    command, config = terminal_command
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "prefer")
    prefix = f"""{shlex.quote(str(executable))} --profile 'lab terminal' --"""
    terminal = handoff.choose("custom", prefix, platform="linux")
    assert terminal is not None
    handoff.launch(command, terminal)

    launch = read_log("custom")
    assert launch["argv"] == [
        "--profile",
        "lab terminal",
        "--",
        "sh",
        "-c",
        _HOLD,
        "th-gui",
        *command,
    ]
    result = read_log("interpreter")
    assert result["config"] == config
    assert result["askpass"] == "prefer"
    assert result["safe_path"]
    _assert_reaped(launch["pid"])


@pytest.mark.parametrize("prefix", ["", "'", "omitted-terminal --"])
def test_unavailable_custom_prefix(standins, prefix):
    assert handoff.choose("custom", prefix, platform="linux") is None


@pytest.mark.parametrize(("name", "script"), _MAC_SCRIPTS)
def test_macos_launch(standins, terminal_command, name, script):
    install, read_log = standins
    install("osascript")
    command, config = terminal_command
    terminal = handoff.choose(name, platform="darwin")
    assert terminal is not None
    handoff.launch(command, terminal)

    argv = read_log("osascript")["argv"]
    assert argv[:-1] == [argument for line in script for argument in ("-e", line)]
    assert argv[-1] == shlex.join(command)
    assert shlex.split(argv[-1]) == command
    result = read_log("interpreter")
    assert result["argv"] == _INTERPRETER_ARGV
    assert result["config"] == config
    assert result["askpass"] is None


def test_no_terminal_gives_copyable_command(terminal_command):
    command, _ = terminal_command
    terminal = handoff.choose("auto", platform="linux")
    assert terminal is None
    with pytest.raises(handoff.HandoffUnavailable) as failure:
        handoff.launch(command, terminal)
    assert shlex.split(failure.value.text) == command


def test_immediate_nonzero_launcher_exit_gives_copyable_command(terminal_command):
    command, _ = terminal_command
    terminal = handoff.choose("custom", "sh -c 'exit 1'", platform="linux")
    assert terminal is not None
    with pytest.raises(handoff.HandoffUnavailable) as failure:
        handoff.launch(command, terminal)
    assert shlex.split(failure.value.text) == command


def test_long_lived_launcher_returns_and_is_reaped(standins, terminal_command):
    install, read_log = standins
    install("linger")
    command, _ = terminal_command
    terminal = handoff.choose("custom", "linger", platform="linux")
    assert terminal is not None
    handoff.launch(command, terminal)
    _assert_reaped(read_log("linger")["pid"])


def test_linux_start_failure_gives_copyable_command(standins, terminal_command):
    install, _ = standins
    executable = install("xterm")
    command, _ = terminal_command
    terminal = handoff.choose("xterm", platform="linux")
    assert terminal is not None
    executable.unlink()
    with pytest.raises(handoff.HandoffUnavailable) as failure:
        handoff.launch(command, terminal)
    assert shlex.split(failure.value.text) == command


@pytest.mark.parametrize(
    ("mode", "cause"),
    [("fail", subprocess.CalledProcessError), ("wait", subprocess.TimeoutExpired)],
)
def test_osascript_failure_gives_copyable_command(
    standins, terminal_command, monkeypatch, mode, cause
):
    install, read_log = standins
    install("osascript")
    command, _ = terminal_command
    monkeypatch.setenv("HANDOFF_OSASCRIPT_MODE", mode)
    monkeypatch.setattr(handoff, "_OSASCRIPT_TIMEOUT", 2)
    terminal = handoff.choose("Terminal", platform="darwin")
    assert terminal is not None
    with pytest.raises(handoff.HandoffUnavailable) as failure:
        handoff.launch(command, terminal)
    assert shlex.split(failure.value.text) == command
    assert isinstance(failure.value.__cause__, cause)
    _assert_reaped(read_log("osascript")["pid"])
