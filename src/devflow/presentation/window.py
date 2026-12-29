from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from devflow.presentation.components import label
from devflow.presentation.controller import DesktopController
from devflow.presentation.dashboard import Dashboard
from devflow.presentation.pages import HistoryPage, SettingsPage


class MainWindow(QMainWindow):
    def __init__(self, controller: DesktopController) -> None:
        super().__init__()
        self._controller = controller
        self.hide_on_close = False
        self._confirmation: QMessageBox | None = None
        self.setWindowTitle("DevFlow")
        self.resize(984, 720)
        self.setMinimumSize(780, 570)

        workspace = QWidget()
        workspace.setObjectName("workspace")
        layout = QHBoxLayout(workspace)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(workspace)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(174)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(14, 26, 14, 14)
        sidebar_layout.setSpacing(18)
        sidebar_layout.addWidget(label("DevFlow", name="brand"))
        self.navigation = QListWidget()
        self.navigation.setAccessibleName("Navigation")
        self.navigation.setObjectName("navigation")
        for title, icon in (
            ("Dashboard", QStyle.StandardPixmap.SP_ComputerIcon),
            ("Run history", QStyle.StandardPixmap.SP_FileDialogDetailedView),
            ("Settings", QStyle.StandardPixmap.SP_FileDialogContentsView),
        ):
            self.navigation.addItem(
                QListWidgetItem(self.style().standardIcon(icon), title)
            )
        sidebar_layout.addWidget(self.navigation, 1)
        layout.addWidget(sidebar)

        self.dashboard = Dashboard()
        self.history = HistoryPage()
        self.settings = SettingsPage(controller.sync.configuration_path)
        self._pages = QStackedWidget()
        for widget in (self.dashboard, self.history, self.settings):
            self._pages.addWidget(widget)
        layout.addWidget(self._pages, 1)
        self.navigation.currentRowChanged.connect(self._pages.setCurrentIndex)
        self.navigation.setCurrentRow(0)

        self.dashboard.project_selected.connect(controller.select_project)
        self.dashboard.environment_selected.connect(controller.select_environment)
        self.dashboard.run_requested.connect(self.request_sync)
        self.dashboard.cancel_requested.connect(controller.cancel_sync)
        self.dashboard.git_requested.connect(controller.refresh_git)
        self.dashboard.launch_requested.connect(controller.request_launch)
        self.settings.reload_requested.connect(controller.load_configuration)

        controller.selection_changed.connect(self._show_selection)
        controller.state_changed.connect(self._show_controls)
        controller.run_updated.connect(self._show_run)
        controller.history_changed.connect(self._show_history)
        controller.git_changed.connect(self._show_git)
        controller.launch_changed.connect(self._show_launch)
        self._show_controls()

        quit_action = self.menuBar().addMenu("DevFlow").addAction("Quit DevFlow")
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(controller.request_quit)

    def restore(self) -> None:
        if self._controller.quitting:
            return
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def open_settings(self) -> None:
        self.navigation.setCurrentRow(self._pages.indexOf(self.settings))
        self.restore()

    def request_sync(self) -> None:
        target = self._controller.sync_target()
        if target is None or self._confirmation is not None:
            return
        if not target.workflow.destructive:
            self._controller.start_sync(target)
            return

        self.restore()
        dialog = QMessageBox(self)
        self._confirmation = dialog
        dialog.setWindowTitle("Confirm destructive sync")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(
            f"Run {target.workflow.name} for {self._controller.target_label}?"
        )
        dialog.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        dialog.setDefaultButton(QMessageBox.StandardButton.No)

        def finish(result: int) -> None:
            self._confirmation = None
            if result == QMessageBox.StandardButton.Yes:
                self._controller.start_sync(target, confirmed=True)
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()

    def _show_selection(self) -> None:
        self.dashboard.show_selection(self._controller)

    def _show_controls(self) -> None:
        self.dashboard.show_controls(self._controller)
        self.settings.result.setText(self._controller.config_message)
        self.settings.reload_button.setEnabled(self._controller.can_reload)

    def _show_history(self) -> None:
        self.history.set_runs(self._controller.history)
        self._show_controls()

    def _show_git(self) -> None:
        self.dashboard.show_git(self._controller)

    def _show_launch(self) -> None:
        self.dashboard.show_launch(self._controller)

    def _show_run(self) -> None:
        if self._controller.run is not None:
            self.dashboard.show_run(self._controller.run, self._controller.run_target)
            self.dashboard.status.setText(self._controller.run_status)
            self.dashboard.cancel_button.setEnabled(self._controller.can_cancel)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self._controller.refresh_git()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.hide_on_close:
            self.hide()
            event.accept()
        else:
            event.ignore()
            self._controller.request_quit()
