import json
import shlex
import subprocess
import sys

import PySide6
import pytest
from fake_th.script import recorded_call
from PySide6.QtCore import QCoreApplication, qVersion

from tunnelholder_gui import check, main
from tunnelholder_gui.contract import SUPPORTED_MINOR
from tunnelholder_gui.ui.settings import (
    Settings,
    configure_settings_names,
    write_settings,
)

_MAJOR, _MINOR = SUPPORTED_MINOR
_VERSION = f"{_MAJOR}.{_MINOR}.0"
_OTHER_VERSION = f"{_MAJOR}.{_MINOR + 1}.0"
_MISSING_PLUGIN = "no-such-test-plugin"
_VERSION_ARGS = ["--version"]
_CONFIG_ARGS = ["config", "path", "--json"]

_MACOS_FAILED_PROBE = """
import os
import runpy
import sys

from PySide6.QtCore import QtMsgType, qInstallMessageHandler

def report(kind, context, message):
    print(message, file=sys.stderr, flush=True)
    if kind == QtMsgType.QtFatalMsg:
        os._exit(1)

qInstallMessageHandler(report)
runpy.run_module("tunnelholder_gui._probe", run_name="__main__")
"""


@pytest.fixture(autouse=True)
def settings_identity():
    previous_org = QCoreApplication.organizationName()
    previous_app = QCoreApplication.applicationName()
    try:
        yield
    finally:
        QCoreApplication.setOrganizationName(previous_org)
        QCoreApplication.setApplicationName(previous_app)


def _version_step(version=_VERSION, **fields):
    step = {
        "argv": _VERSION_ARGS,
        "env": {},
        "exit": 0,
        "stdout": f"tunnelholder {version}\n",
        "stderr": [],
    }
    return {**step, **fields}


@pytest.fixture
def run_fake_cli(monkeypatch, tmp_path, fake_th):
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    monkeypatch.setenv("PATH", str(bin_path))
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "force")
    monkeypatch.setenv("PYTHONSAFEPATH", "")
    monkeypatch.setenv(
        "TUNNELHOLDER_CONFIG", str(tmp_path / "config files/config.toml")
    )

    def install(*steps):
        program, read_log = fake_th(*steps)
        python = shlex.quote(program[0])
        fake = shlex.join(program)
        wrapper = tmp_path / "test-python"
        macos_probe = ""
        if sys.platform == "darwin":
            # Capture the real Qt failure without generating a macOS crash report.
            macos_probe = (
                f'if [ "$2" = tunnelholder_gui._probe ] && '
                f'[ "$QT_QPA_PLATFORM" = {_MISSING_PLUGIN} ]; then\n'
                f"    exec {python} -c {shlex.quote(_MACOS_FAILED_PROBE)}\n"
                "fi\n"
            )
        wrapper.write_text(
            "#!/bin/sh\n"
            "ulimit -c 0\n"
            'if [ "$1" = -m ] && [ "$2" = tunnelholder ]; then\n'
            "    shift 2\n"
            f'    exec {fake} "$@"\n'
            "fi\n"
            f"{macos_probe}"
            f'exec {python} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o700)
        monkeypatch.setattr(sys, "executable", str(wrapper))
        return read_log

    return install


@pytest.mark.parametrize(
    ("scenario", "version", "file_status"),
    [
        ("config-path-override", _VERSION, "exists"),
        ("config-path-missing", f"{_VERSION}rc1", "missing"),
    ],
)
def test_offscreen_report(
    scenario, version, file_status, run_fake_cli, capsys, tmp_path
):
    read_log = run_fake_cli(_version_step(version), recorded_call(scenario))
    assert main(["--check"]) == 0
    report = capsys.readouterr().out
    assert f"Qt: {qVersion()}\n" in report
    assert f"PySide6: {PySide6.__version__}\n" in report
    assert "Platform plugin: offscreen\n" in report
    assert "System tray: none: the GUI runs as a window only\n" in report
    assert "Notifications: none without a tray\n" in report
    assert "Terminal: none found\n" in report
    assert f"TunnelHolder version: {version} (supported)\n" in report
    relative = (
        "config files/config.toml"
        if scenario == "config-path-override"
        else ".config/tunnelholder/config.toml"
    )
    assert f"Configuration: {tmp_path / relative} ({file_status})\n" in report

    version_call, config_call = read_log()
    assert version_call["argv"] == _VERSION_ARGS
    assert config_call["argv"] == _CONFIG_ARGS
    for call in (version_call, config_call):
        assert call["config"] == str(tmp_path / "config files/config.toml")
        assert call["askpass"] == "never"
        assert call["stdin"] == "null"
        assert call["sid"] == call["pid"]
        assert call["tty"] is False


def test_failed_plugin_still_checks_terminal_and_cli(run_fake_cli, capsys, monkeypatch):
    run_fake_cli(_version_step(), recorded_call("config-path-missing"))
    monkeypatch.setenv("QT_QPA_PLATFORM", _MISSING_PLUGIN)
    assert check.main() == 1
    report = capsys.readouterr().out
    assert "Qt probe:" in report
    assert f'Qt platform plugin "{_MISSING_PLUGIN}"' in report
    if sys.platform == "linux":
        assert "libxcb-cursor0" in report
        assert (
            "https://github.com/flin2/tunnelholder-gui/blob/main/docs/install.md"
            in report
        )
    assert "Terminal: none found\n" in report
    assert f"TunnelHolder version: {_VERSION} (supported)\n" in report
    assert "(missing)" in report


def test_version_mismatch(run_fake_cli, capsys):
    step = recorded_call("config-path-missing")
    envelope = json.loads(step["stdout"])
    envelope["tunnelholder"] = _OTHER_VERSION
    step["stdout"] = json.dumps(envelope)
    read_log = run_fake_cli(_version_step(_OTHER_VERSION), step)
    assert check.main() == 1
    report = capsys.readouterr().out
    assert "Platform plugin: offscreen\n" in report
    assert f"{_OTHER_VERSION!r} (unsupported, expected {_MAJOR}.{_MINOR}.x)" in report
    assert "Configuration: TunnelHolder reported version" in report
    assert [call["argv"] for call in read_log()] == [_VERSION_ARGS, _CONFIG_ARGS]


def test_missing_cli(run_fake_cli, capsys):
    missing = {"exit": 1, "stdout": "", "stderr": ["No module named tunnelholder"]}
    run_fake_cli(
        _version_step(**missing), recorded_call("config-path-missing", **missing)
    )
    assert check.main() == 1
    report = capsys.readouterr().out
    assert (
        "TunnelHolder version: install tunnelholder in the GUI's Python environment"
        in report
    )
    assert (
        "Configuration: install tunnelholder in the GUI's Python environment" in report
    )


@pytest.mark.parametrize("has_envelope", [False, True], ids=["stderr", "envelope"])
def test_config_error_does_not_change_exit_status(
    run_fake_cli, capsys, tmp_path, has_envelope
):
    step = recorded_call("config-path-missing", exit=2)
    path = tmp_path / "office/config.toml"
    message = f"{path}: cannot read configuration: Not a directory"
    fix = "Choose a configuration path in a directory."
    if has_envelope:
        envelope = json.loads(step["stdout"])
        envelope.update(
            ok=False,
            data={},
            problems=[{"code": "config-read", "message": message, "fix": fix}],
        )
        step["stdout"] = json.dumps(envelope)
    else:
        step.update(stdout="", stderr=[message])

    run_fake_cli(_version_step(), step)
    assert check.main() == 0
    report = capsys.readouterr().out
    assert "Configuration: exited with status 2" in report
    assert f"  {message}\n" in report
    if has_envelope:
        assert f"  {fix}\n" in report


def test_uses_saved_terminal(run_fake_cli, capsys, tmp_path):
    run_fake_cli(_version_step(), recorded_call("config-path-missing"))
    configure_settings_names()
    if sys.platform == "darwin":
        launcher = "osascript"
        selection = "iTerm2"
        settings = Settings(macos_terminal=selection)
    else:
        launcher = "office-terminal"
        selection = launcher
        settings = Settings(linux_terminal="custom", linux_custom=f"{launcher} --")
    executable = tmp_path / "bin" / launcher
    executable.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    executable.chmod(0o700)
    assert write_settings(settings)
    QCoreApplication.setOrganizationName("example")
    QCoreApplication.setApplicationName("setup-test")

    assert check.main() == 0
    assert f"Terminal: {selection}\n" in capsys.readouterr().out


def test_probe_timeout_is_bounded(run_fake_cli, capsys, monkeypatch):
    run_fake_cli(_version_step(), recorded_call("config-path-missing"))
    run = subprocess.run

    def timeout_probe(argv, **kwargs):
        assert kwargs["env"]["PYTHONSAFEPATH"] == "1"
        if argv[2] == "tunnelholder_gui._probe":
            assert argv == [sys.executable, "-m", "tunnelholder_gui._probe"]
            assert kwargs["env"]["SSH_ASKPASS_REQUIRE"] == "force"
            assert kwargs["timeout"] == 20
            stderr = b"discard this old line\n" + b"detail\n" * 7 + b"last diagnostic\n"
            raise subprocess.TimeoutExpired(argv, 20, stderr=stderr)
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", timeout_probe)
    assert check.main() == 1
    report = capsys.readouterr().out
    assert "Qt probe: timed out after 20 seconds" in report
    assert "last diagnostic" in report
    assert "discard this old line" not in report
    assert f"TunnelHolder version: {_VERSION} (supported)\n" in report
