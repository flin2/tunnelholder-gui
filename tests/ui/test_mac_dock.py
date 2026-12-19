import plistlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tunnelholder_gui.ui import mac_dock


def test_dock_launcher_is_private_and_preserves_interpreter(monkeypatch, tmp_path):
    foundation = Mock()
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    host = foundation.NSBundle.mainBundle.return_value
    host.bundlePath.return_value = "Python.app"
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
