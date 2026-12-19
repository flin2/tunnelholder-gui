import plistlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tunnelholder_gui import app
from tunnelholder_gui.ui import mac_dock


@pytest.mark.parametrize("host_path", ["Python.app", "/venv/bin", None])
def test_dock_launcher_is_private_and_preserves_interpreter(
    monkeypatch, tmp_path, host_path
):
    foundation = Mock()
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    host = foundation.NSBundle.mainBundle.return_value
    host.bundlePath.return_value = host_path
    source = tmp_path / "Python"
    source.write_bytes(b"test launcher")
    host.executablePath.return_value = str(source)
    paths = []

    def launch(argv, *, executable, env, check):
        paths.append(executable)
        assert executable.read_bytes() == source.read_bytes()
        contents = executable.parents[1]
        assert contents.parent.name == "TunnelHolder.app"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        assert info["CFBundleExecutable"] == executable.name == "TunnelHolder"
        assert info["CFBundleDisplayName"] == "TunnelHolder"
        assert argv[0] == env["__PYVENV_LAUNCHER__"] == sys.executable
        assert argv[-2:] == ["-m", "tunnelholder_gui"]
        return SimpleNamespace(returncode=17)

    monkeypatch.setattr(mac_dock.subprocess, "run", launch)
    assert mac_dock.run_in_bundle() == 17
    assert not paths[0].exists()
    assert Path(source).read_bytes() == b"test launcher"
    host.bundlePath.return_value = "TunnelHolder.app"
    assert mac_dock.run_in_bundle() is None
    assert len(paths) == 1


def test_launcher_does_not_relaunch_without_bundle_metadata(tmp_path, monkeypatch):
    foundation = Mock()
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    host = foundation.NSBundle.mainBundle.return_value
    host.bundlePath.return_value = None
    source = tmp_path / "python"
    source.write_bytes(b"test launcher")
    host.executablePath.return_value = str(source)

    def launch(argv, *, executable, env, check):
        with monkeypatch.context() as child:
            child.setattr(host, "executablePath", lambda: str(executable))
            child.setattr(mac_dock.os, "environ", env)
            child.setattr(mac_dock.subprocess, "run", Mock(side_effect=AssertionError))
            assert mac_dock.run_in_bundle() is None
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(mac_dock.subprocess, "run", launch)
    assert mac_dock.run_in_bundle() == 0


def test_missing_executable_reports_install_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    foundation = Mock()
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    foundation.NSBundle.mainBundle.return_value.executablePath.return_value = None
    monkeypatch.setattr(sys, "platform", "darwin")
    assert app.main(["--install-app"]) == 1
    assert "Cannot install TunnelHolder.app" in capsys.readouterr().err
    assert not (tmp_path / "Applications/TunnelHolder.app").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="requires PyObjC")
def test_reopen_selector_and_scoped_registration(monkeypatch, qtbot):
    from tunnelholder_gui.ui import mac_reopen

    manager = Mock()
    monkeypatch.setattr(mac_reopen, "NSAppleEventManager", manager)
    events = manager.sharedAppleEventManager.return_value
    callback = Mock()
    with mac_reopen.handle_reopen(callback):
        register = events.setEventHandler_andSelector_forEventClass_andEventID_
        assert not register.called
        qtbot.waitUntil(lambda: register.called)
        handler, selector, kind, event = register.call_args.args
        assert selector == "reopen:reply:"
        assert handler.respondsToSelector_(selector)
        handler.reopen_reply_(None, None)
        callback.assert_called_once_with()
    events.removeEventHandlerForEventClass_andEventID_.assert_called_once_with(
        kind, event
    )


@pytest.mark.skipif(sys.platform != "darwin", reason="requires Cocoa")
def test_cocoa_launch_preserves_reopen_handler():
    # A fresh application is essential. Registration on an already running
    # QApplication cannot detect launch-time replacement of the handler.
    script = """
from Foundation import NSAppleEventDescriptor as D
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from tunnelholder_gui.ui.mac_reopen import handle_reopen

app = QApplication(["reopen-test", "-platform", "cocoa"])
received = []

def reopen():
    received.append(True)
    app.quit()

def send():
    event = D.appleEventWithEventClass_eventID_targetDescriptor_returnID_transactionID_(
        int.from_bytes(b"aevt", "big"), int.from_bytes(b"rapp", "big"),
        D.currentProcessDescriptor(), -1, 0
    )
    event.sendEventWithOptions_timeout_error_(1, 1, None)

with handle_reopen(reopen):
    QTimer.singleShot(100, send)
    QTimer.singleShot(5000, app.quit)
    app.exec()
assert received == [True], received
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_spotlight_launcher(tmp_path, monkeypatch, qapp):
    home = tmp_path / "User's home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    foundation = Mock()
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    source = tmp_path / "python"
    source.write_text('#!/bin/sh\necho "$__PYVENV_LAUNCHER__"\necho "$@"\n')
    source.chmod(0o755)
    foundation.NSBundle.mainBundle.return_value.executablePath.return_value = str(
        source
    )
    target = mac_dock.install_app()
    assert target == home / "Applications/TunnelHolder.app"
    contents = target / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert info["CFBundleDisplayName"] == "TunnelHolder"
    assert (contents / "Resources" / info["CFBundleIconFile"]).read_bytes()[
        :4
    ] == b"icns"
    entry = contents / "MacOS" / info["CFBundleExecutable"]
    result = subprocess.check_output([entry], text=True)
    assert result.splitlines() == [sys.executable, "-I -m tunnelholder_gui"]
    with pytest.raises(FileExistsError):
        mac_dock.install_app()
