from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from devflow.domain.configuration import LaunchKind
from devflow.presentation.controller import DesktopController
from devflow.presentation.dashboard import LAUNCH_LABELS
from devflow.presentation.icons import menu_bar_icon
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.profile_pages import confirm_and_switch


class MenuBar(QSystemTrayIcon):
    open_requested = Signal()
    settings_requested = Signal()
    run_requested = Signal()
    widget_toggled = Signal(bool)
    widget_restore_requested = Signal()

    def __init__(
        self,
        controller: DesktopController,
        profiles: ProfileController | None = None,
    ) -> None:
        super().__init__(menu_bar_icon(), controller)
        self._controller = controller
        self._profiles = profiles
        self._menu = QMenu()
        self.target = self._menu.addAction("")
        self.status = self._menu.addAction("")
        self.target.setEnabled(False)
        self.status.setEnabled(False)
        self.ssh_status = self._menu.addAction("")
        self.ssh_status.setEnabled(False)
        self.ssh_status.setVisible(False)
        self._menu.addSeparator()
        self.run_action = self._menu.addAction("Run Sync", self.run_requested.emit)
        self.cancel_action = self._menu.addAction("Cancel Sync", controller.cancel_sync)
        self._menu.addSeparator()
        self.launch_actions: dict[LaunchKind, QAction] = {}
        for kind, title in LAUNCH_LABELS.items():
            action = self._menu.addAction(
                f"Open in {title}",
                lambda _checked=False, kind=kind: controller.request_launch(kind),
            )
            self.launch_actions[kind] = action
        self._menu.addSeparator()
        self.widget_action = self._menu.addAction("Show Compact Widget")
        self.widget_action.setCheckable(True)
        self.widget_action.toggled.connect(self.widget_toggled.emit)
        self.open_action = self._menu.addAction(
            "Open DevFlow Window", self.open_requested.emit
        )
        if profiles is not None:
            self._menu.addSeparator()
            self.switch_menu = self._menu.addMenu("Switch Profile")
            self.manage_profiles_action = self._menu.addAction(
                "Manage Profiles…", self.settings_requested.emit
            )
        else:
            self.switch_menu = None
            self.manage_profiles_action = None
        self.settings_action = self._menu.addAction(
            "Settings…", self.settings_requested.emit
        )
        self._menu.addSeparator()
        self.quit_action = self._menu.addAction("Quit DevFlow", controller.request_quit)
        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)
        controller.state_changed.connect(self.refresh)
        controller.run_updated.connect(self.refresh)
        controller.launch_changed.connect(self.refresh)
        if controller.remote is not None:
            controller.remote.changed.connect(self.refresh)
        if profiles is not None:
            profiles.changed.connect(self.refresh)
        self._menu.aboutToShow.connect(self.refresh)
        self.refresh()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # DEV-015: the tray icon restores the widget (the primary interface),
        # not the full application window — that stays behind the explicit
        # "Open DevFlow Window" action.
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.widget_restore_requested.emit()

    def set_widget_visible(self, visible: bool) -> None:
        with QSignalBlocker(self.widget_action):
            self.widget_action.setChecked(visible)

    def refresh(self) -> None:
        controller = self._controller
        self.target.setText(controller.target_label.replace("&", "&&"))
        status = controller.run_status
        if controller.run is not None:
            status = f"{status} · {controller.run_target}"
        self.status.setText(status.replace("&", "&&"))
        remote = controller.remote
        ssh = f"SSH {remote.state.value.lower()}" if remote and remote.target else ""
        self.ssh_status.setVisible(bool(ssh))
        self.ssh_status.setText(ssh)
        self.setToolTip(
            "\n".join(filter(None, ("DevFlow", controller.target_label, status, ssh)))
        )
        self.run_action.setEnabled(controller.can_run)
        self.cancel_action.setEnabled(controller.can_cancel)
        for kind, action in self.launch_actions.items():
            available = controller.launch_available(kind)
            action.setEnabled(available)
            reason = controller.launch_reason(kind)
            action.setStatusTip(reason)
            action.setToolTip(reason)
        if self.switch_menu is not None and self._profiles is not None:
            self._refresh_switch_menu()

    def _refresh_switch_menu(self) -> None:
        profiles = self._profiles
        menu = self.switch_menu
        menu.clear()
        blockers = profiles.switch_blockers()
        others = [
            entry
            for entry in profiles.registry.profiles
            if entry.data_directory != profiles.current_directory
        ]
        if not others:
            action = menu.addAction("No other profiles registered")
            action.setEnabled(False)
            return
        for entry in others:
            action = menu.addAction(
                entry.display_name,
                lambda _checked=False, entry=entry: confirm_and_switch(
                    None, profiles, entry
                ),
            )
            action.setEnabled(not blockers)
            if blockers:
                action.setToolTip(blockers[0])
