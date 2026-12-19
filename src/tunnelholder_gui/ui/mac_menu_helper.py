"""Standalone AppKit menu process. Only the parent interprets action tokens."""

import base64
import json
import os

import AppKit as A
import objc
from Foundation import (
    NSFileHandle,
    NSFileHandleNotificationDataItem,
    NSFileHandleReadCompletionNotification,
    NSNotificationCenter,
    NSObject,
    NSRunLoopCommonModes,
)


def emit(event, value):
    print(json.dumps([event, value]), flush=True)


def image(encoded, size):
    icon = A.NSImage.alloc().initWithData_(base64.b64decode(encoded))
    icon.setSize_((size, size))
    return icon


class TunnelHolderMenu(NSObject, protocols=[objc.protocolNamed("NSMenuDelegate")]):
    def menuWillOpen_(self, menu):
        self.tracking = True
        emit("open", self.revision)

    def menuDidClose_(self, menu):
        self.tracking = False
        # Finish delivering the click before removing the old native items.
        self.performSelector_withObject_afterDelay_("applyPending:", None, 0)

    @objc.IBAction
    def choose_(self, sender):
        emit("click", sender.tag())

    @objc.python_method
    def activate_parent(self):
        parent = A.NSRunningApplication.runningApplicationWithProcessIdentifier_(
            os.getppid()
        )
        if parent is not None:
            app = A.NSApplication.sharedApplication()
            if hasattr(app, "yieldActivationToApplication_"):
                app.yieldActivationToApplication_(parent)
                parent.activateFromApplication_options_(
                    A.NSRunningApplication.currentApplication(), 0
                )
            else:
                parent.activateWithOptions_(A.NSApplicationActivateIgnoringOtherApps)

    @objc.typedSelector(b"v@:@")
    def received_(self, notification):
        data = bytes(notification.userInfo()[NSFileHandleNotificationDataItem])
        if not data:
            A.NSApplication.sharedApplication().terminate_(None)
            return
        self.buffer.extend(data)
        while b"\n" in self.buffer:
            line, _, self.buffer = self.buffer.partition(b"\n")
            message = json.loads(line)
            if "ping" in message:
                emit("pong", 0)
                continue
            if "activate" in message:
                # Transfer focus only after the GUI has accepted a current token.
                try:
                    self.activate_parent()
                except objc.error:
                    pass
                continue
            self.pending = message
            if self.tracking:
                emit("deferred", self.pending["revision"])
            else:
                self.applyPending_(None)
        self.pipe.readInBackgroundAndNotifyForModes_([NSRunLoopCommonModes])

    @objc.typedSelector(b"v@:@")
    def applyPending_(self, unused):
        if self.tracking or self.pending is None:
            return
        # Re-arm the parent's deadline before the first AppKit write after
        # a deferred acknowledgement. A stuck menu must not strand a hidden GUI.
        update, self.pending = self.pending, None
        emit("applying", update["revision"])
        self.revision = update["revision"]
        menu = A.NSMenu.alloc().initWithTitle_("TunnelHolder")
        menu.setFont_(
            A.NSFont.menuFontOfSize_(max(15, A.NSFont.menuFontOfSize_(0).pointSize()))
        )
        menu.setAutoenablesItems_(False)
        menu.setDelegate_(self)
        icons = {}
        for row in update["rows"]:
            if row is None:
                menu.addItem_(A.NSMenuItem.separatorItem())
                continue
            token = row.get("token")
            item = menu.addItemWithTitle_action_keyEquivalent_(
                row["label"], "choose:" if token else None, ""
            )
            item.setEnabled_(bool(token))
            if token:
                item.setTarget_(self)
                item.setTag_(token)
            if "icon" in row:
                index = row["icon"]
                if index not in icons:
                    icons[index] = image(update["icons"][index], 16)
                item.setImage_(icons[index])
        icon = image(update["icon"], 19)
        icon.setTemplate_(True)
        self.status.button().setImage_(icon)
        self.status.button().setToolTip_(update["tooltip"])
        self.status.setMenu_(menu)
        emit("applied", self.revision)


def main():
    app = A.NSApplication.sharedApplication()
    app.setActivationPolicy_(A.NSApplicationActivationPolicyAccessory)
    if app.activationPolicy() != A.NSApplicationActivationPolicyAccessory:
        raise SystemExit(1)
    owner = TunnelHolderMenu.alloc().init()
    owner.status = A.NSStatusBar.systemStatusBar().statusItemWithLength_(
        A.NSVariableStatusItemLength
    )
    owner.buffer = bytearray()
    owner.pending = None
    owner.tracking = False
    owner.pipe = NSFileHandle.fileHandleWithStandardInput()
    NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
        owner, "received:", NSFileHandleReadCompletionNotification, owner.pipe
    )
    owner.pipe.readInBackgroundAndNotifyForModes_([NSRunLoopCommonModes])
    app.run()


if __name__ == "__main__":
    main()
