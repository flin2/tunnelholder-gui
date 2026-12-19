"""Handle the Dock reopen Apple event separately from application activation."""

from contextlib import contextmanager

import objc
from Foundation import NSAppleEventManager, NSObject
from PySide6.QtCore import QTimer

_REOPEN = (int.from_bytes(b"aevt", "big"), int.from_bytes(b"rapp", "big"))


class TunnelHolderReopen(NSObject):
    @objc.typedSelector(b"v@:@@")
    def reopen_reply_(self, event, reply):
        self.callback()


@contextmanager
def handle_reopen(callback):
    manager = NSAppleEventManager.sharedAppleEventManager()
    handler = TunnelHolderReopen.alloc().init()
    handler.callback = callback

    # AppKit installs its own reopen handler during application launch. Register
    # on the first Qt turn so that launch cannot replace ours.
    def install():
        manager.setEventHandler_andSelector_forEventClass_andEventID_(
            handler, "reopen:reply:", *_REOPEN
        )

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(install)
    timer.start(0)
    try:
        yield
    finally:
        if timer.isActive():
            timer.stop()
        else:
            manager.removeEventHandlerForEventClass_andEventID_(*_REOPEN)
