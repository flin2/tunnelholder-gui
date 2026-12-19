from contextlib import contextmanager

from PySide6.QtWidgets import QMessageBox


def connection_prompt(qtbot, window, name="disconnectPrompt"):
    def visible():
        return next(
            (box for box in window.findChildren(QMessageBox, name) if box.isVisible()),
            None,
        )

    qtbot.waitUntil(lambda: visible() is not None, timeout=10_000)
    return visible()


def confirm_button(prompt):
    return next(
        button
        for button in prompt.buttons()
        if prompt.buttonRole(button) == QMessageBox.ButtonRole.DestructiveRole
    )


def confirm_disconnect(qtbot, window):
    confirm_button(connection_prompt(qtbot, window)).click()


@contextmanager
def hold_poll_result(qtbot, poller):
    """Deliver this status result to the poller only after the action."""
    run = poller._run
    run.finished.disconnect(poller._finished)
    with qtbot.waitSignal(run.finished, timeout=10_000) as completed:
        pass
    try:
        yield
    finally:
        with qtbot.waitSignal(poller.polled, timeout=10_000):
            poller._finished(completed.args[0])
