"""Deliver desktop notifications without creating an in-process status item."""

import objc
from Foundation import NSObject, NSUserNotification, NSUserNotificationCenter


class MacAlerts(
    NSObject, protocols=[objc.protocolNamed("NSUserNotificationCenterDelegate")]
):
    @objc.python_method
    def deliver(self, title, text):
        center = NSUserNotificationCenter.defaultUserNotificationCenter()
        if center is None:
            return
        center.setDelegate_(self)
        message = NSUserNotification.alloc().init()
        message.setTitle_(title)
        message.setInformativeText_(text)
        center.deliverNotification_(message)

    def userNotificationCenter_shouldPresentNotification_(self, center, notification):
        return True

    def userNotificationCenter_didActivateNotification_(self, center, notification):
        self.clicked()
