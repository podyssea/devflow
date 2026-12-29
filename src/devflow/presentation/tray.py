from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from devflow.presentation.controller import DesktopController
from devflow.presentation.icons import menu_bar_icon


class MenuBar(QSystemTrayIcon):
    open_requested = Signal()
    settings_requested = Signal()
    run_requested = Signal()

    def __init__(self, controller: DesktopController) -> None:
        super().__init__(menu_bar_icon(), controller)
        self._controller = controller
        self._menu = QMenu()
        self.target = self._menu.addAction("")
        self.status = self._menu.addAction("")
        self.target.setEnabled(False)
        self.status.setEnabled(False)
        self._menu.addSeparator()
        self.run_action = self._menu.addAction("Run Sync", self.run_requested.emit)
        self.cancel_action = self._menu.addAction("Cancel Sync", controller.cancel_sync)
        self._menu.addSeparator()
        self.open_action = self._menu.addAction(
            "Open DevFlow", self.open_requested.emit
        )
        self.settings_action = self._menu.addAction(
            "Settings…", self.settings_requested.emit
        )
        self._menu.addSeparator()
        self.quit_action = self._menu.addAction("Quit DevFlow", controller.request_quit)
        self.setContextMenu(self._menu)
        controller.state_changed.connect(self.refresh)
        controller.run_updated.connect(self.refresh)
        self._menu.aboutToShow.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        controller = self._controller
        self.target.setText(controller.target_label.replace("&", "&&"))
        status = controller.run_status
        if controller.run is not None:
            status = f"{status} · {controller.run_target}"
        self.status.setText(status.replace("&", "&&"))
        self.setToolTip(f"DevFlow\n{controller.target_label}\n{status}")
        self.run_action.setEnabled(controller.can_run)
        self.cancel_action.setEnabled(controller.can_cancel)
