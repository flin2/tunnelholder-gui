"""Start the TunnelHolder desktop application."""

import os
import sys
from collections.abc import Callable, Sequence

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from ..handoff import Terminal
from ..model import Overall, RowKey, Snapshot, overall
from . import diagnose, updates
from .app_icon import make_app_icon
from .mac_menu import MacMenu
from .notify import Notifications
from .settings import (
    Settings,
    configure_settings_names,
    read_settings,
    write_settings,
)
from .tray import build_menu, make_icon, tooltip
from .window import Window, _PollFailure


def _mac_dock_icon() -> None:
    # Cocoa can restore the interpreter icon when changing activation policy.
    import AppKit

    data = QBuffer()
    data.open(QIODevice.OpenModeFlag.WriteOnly)
    if QApplication.windowIcon().pixmap(512).save(data, "PNG"):
        image = AppKit.NSImage.alloc().initWithData_(bytes(data.data()))
        AppKit.NSApplication.sharedApplication().setApplicationIconImage_(image)


class DesktopWindow(Window):
    """Run the window with persisted settings and the optional tray."""

    def __init__(
        self,
        *,
        program: Sequence[str] | None = None,
        tray_available: Callable[[], bool] | None = None,
        tray_factory: Callable[[Window], QSystemTrayIcon] | None = None,
    ) -> None:
        configure_settings_names()
        self.settings = Settings()
        super().__init__(program=program, terminal_provider=self._choose_terminal)
        self._dock_close = QTimer(self)
        self._dock_close.setSingleShot(True)
        self._dock_close.timeout.connect(self._finish_dock_close)
        self.settings = read_settings(self.log.append)
        self.poller.set_interval(self.settings.poll_interval)

        available = (tray_available or QSystemTrayIcon.isSystemTrayAvailable)()
        if (
            available
            and tray_factory is None
            and QApplication.platformName() == "cocoa"
        ):
            self.tray = MacMenu(self)
            self.tray.unavailable.connect(self._menu_unavailable)
        else:
            self.tray = (tray_factory or QSystemTrayIcon)(self) if available else None
        QApplication.setQuitOnLastWindowClosed(not available)
        self.set_close_hides(available)
        self.set_tray_note_visible(not available)
        if self.tray is not None:
            self._tray_menu = QMenu(self)
            self._tray_state: tuple[Overall, bool] | None = None
            self._tray_menu.aboutToShow.connect(self._watch_changed)
            self.tray.setContextMenu(self._tray_menu)
            self.poller.polled.connect(self._tray_polled)
            self.poller.poll_failed.connect(self._update_tray)
            self.actions.busy_changed.connect(self._update_tray)
            self.actions.targets_changed.connect(self._update_tray)
            self._refresh_menu.changed.connect(self._update_tray)
            self._diagnose_menu.changed.connect(self._update_tray)
            self.quit_finished.connect(self.tray.hide)
            self._update_tray()
            self.tray.show()
        self._notifications = Notifications(self)

    def showEvent(self, event) -> None:
        if (
            not event.spontaneous()
            and self.tray is not None
            and QApplication.platformName() == "cocoa"
        ):
            self._configure_mac_menu_bar()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        # Closing hides the window explicitly. Minimizing must keep its Dock tile.
        if (
            self.isHidden()
            and not self._quitting
            and self.settings.show_in_dock
            and self.tray is not None
            and QApplication.platformName() == "cocoa"
        ):
            import AppKit

            app = AppKit.NSApplication.sharedApplication()
            if app.isActive():
                # Let AppKit switch menu bars before removing our Dock tile.
                # The status item lives in the separate menu process.
                app.hide_(None)
                self._dock_close.start(100)
            else:
                self._configure_mac_menu_bar()

    def _finish_dock_close(self) -> None:
        if self.isHidden() and not self._quitting and self.tray is not None:
            self._configure_mac_menu_bar()

    def _menu_unavailable(self) -> None:
        self.set_close_hides(False)
        self.set_tray_note_visible(True)
        self.tray = None
        self._configure_mac_menu_bar()
        self._open_from_tray()

    def _configure_mac_menu_bar(self) -> None:
        import AppKit

        app = AppKit.NSApplication.sharedApplication()
        show_in_dock = self.tray is None or (
            self.settings.show_in_dock and not self.isHidden()
        )
        policy = (
            AppKit.NSApplicationActivationPolicyRegular
            if show_in_dock
            else AppKit.NSApplicationActivationPolicyAccessory
        )
        if not self.isHidden():
            self._dock_close.stop()
            if app.isHidden():
                app.unhideWithoutActivation()
        app.setActivationPolicy_(policy)
        if show_in_dock:
            QTimer.singleShot(0, self, _mac_dock_icon)
        # The setter can return False when the policy is already in effect.
        if app.activationPolicy() != policy:
            self.log.append(
                "macOS did not show the Dock icon."
                if show_in_dock
                else "macOS kept the Dock icon visible."
            )

    def _mac_reopen(self) -> None:
        if self.isHidden() or self.isMinimized():
            self._open_from_tray()

    def _choose_terminal(self) -> Terminal | None:
        return self.settings.choose_terminal()

    def apply_settings(self, settings: Settings) -> bool:
        """Apply preferences for this session and save them for the next."""
        if settings.poll_interval != self.settings.poll_interval:
            self.poller.set_interval(settings.poll_interval)
        dock_changed = self.settings.show_in_dock != settings.show_in_dock
        self.settings = settings
        if (
            dock_changed
            and self.tray is not None
            and QApplication.platformName() == "cocoa"
        ):
            self._configure_mac_menu_bar()
        return write_settings(settings)

    def _tray_polled(self, snapshot: Snapshot, _changes: list) -> None:
        if snapshot.generation == self.poller.generation:
            self._update_tray()

    def _update_tray(self) -> None:
        if self.tray is None:
            return
        state = overall(self.latest_snapshot, bool(self._busy))
        stale = isinstance(self._status_notice, _PollFailure)
        if (state, stale) != self._tray_state:
            self.tray.setIcon(make_icon(state, stale=stale))
            self.tray.setToolTip(tooltip(state, stale=stale))
            self._tray_state = (state, stale)

        running = not self._quitting
        interlock = ""
        if self._blocked:
            interlock = "TunnelHolder setup needs attention"
        elif self.config_path is not None and not self._config_exists:
            interlock = "Open TunnelHolder to create a configuration"
        elif self._status_error:
            interlock = "Configuration error"
        elif self.poller.generation > 0 and not self.actions.targets_valid():
            interlock = "Configuration changed: refreshing"
        elif stale:
            interlock = "Status unavailable"

        build_menu(
            self.latest_snapshot,
            self.actions,
            menu=self._tray_menu,
            trigger=self._trigger_tray if running else None,
            enabled=self._action_enabled,
            footer=(
                ("Open TunnelHolder", self._open_from_tray, running),
                ("Refresh", self.refresh, running and self._refresh_menu.isEnabled()),
                ("Diagnose", self._diagnose_from_tray, running and not self._blocked),
                ("Quit", self._quit_from_tray, running),
            ),
            interlock=interlock,
            stale=stale,
            busy_keys=self._busy,
        )

        if isinstance(self.tray, MacMenu):
            self.tray.publish()

    def _trigger_tray(self, key: RowKey, operation: str, generation: int) -> None:
        if self._quitting:
            return
        if operation == "cancel":
            self._cancel_action(key)
            return

        self._watch_changed()
        if (
            self._targets_ready()
            and generation == self.poller.generation
            and not self.actions.refresh_pending(key)
        ):
            if self.isVisible() and not self.isMinimized():
                self.focus_row(key)
            self._start_action(key, operation, generation, terminal=False)

    def _highlight_notification(self, key: RowKey) -> None:
        if key[0] == "tunnel" and key[2] in self._collapsed:
            self._toggle_group(key[2])
        self._show_page(key[0])
        self._select_row(key)
        self._reveal_row(self._rows[key])

    def _open_from_tray(self) -> None:
        if not self._quitting:
            self.focus_row(self._selected)

    def _diagnose_from_tray(self) -> None:
        if not self._quitting and not self._blocked:
            self._open_from_tray()
            diagnose.open_diagnose(self)

    def _quit_from_tray(self) -> None:
        if self._busy or self.runner.action_running:
            self._open_from_tray()
        self.request_quit()

    def _begin_quit(self) -> None:
        super()._begin_quit()
        if self.tray is not None:
            self._update_tray()


class _Application(QApplication):
    quit_request: Callable[[], None] | None = None

    def event(self, event: QEvent) -> bool:
        # Cocoa asks the application to quit even if the main window is hidden.
        if event.type() == QEvent.Type.Quit and self.quit_request is not None:
            event.ignore()
            self.quit_request()
            return True
        return super().event(event)

    def helper_stopped(self) -> None:
        self.quit_request = None
        self.quit()


def run(argv: Sequence[str] | None = None) -> int:
    # Start with the correct identity even if the Dock is enabled later.
    if sys.platform == "darwin" and os.getenv("QT_QPA_PLATFORM", "cocoa") == "cocoa":
        from .mac_dock import run_in_bundle

        result = run_in_bundle()
        if result is not None:
            return result
    app = _Application([sys.argv[0], *(sys.argv[1:] if argv is None else argv)])
    app.setWindowIcon(make_app_icon())
    if sys.platform == "linux":
        app.setStyle("Fusion")

    window = DesktopWindow()
    helper = window.findChild(MacMenu)
    if helper is None:
        window.quit_finished.connect(app.quit)
    else:
        app.quit_request = window._quit_from_tray
        helper.stopped.connect(app.helper_stopped)
    window.show()
    updates.report_failure(window)
    if helper is not None and app.platformName() == "cocoa":
        from .mac_reopen import handle_reopen

        with handle_reopen(window._mac_reopen):
            return app.exec()
    return app.exec()
