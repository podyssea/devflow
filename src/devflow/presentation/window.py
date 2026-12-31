from PySide6.QtCore import QEvent
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from devflow.domain.remote import OperationStatus
from devflow.presentation.components import label
from devflow.presentation.controller import DesktopController
from devflow.presentation.dashboard import Dashboard
from devflow.presentation.icons import (
    containers_icon,
    dashboard_icon,
    history_icon,
    logs_icon,
    mark_icon,
    settings_icon,
)
from devflow.presentation.pages import HistoryPage, SettingsPage
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.remote_pages import ContainersPage, LogsPage, operation_text
from devflow.presentation.sync_dialog import SyncConfirmation
from devflow.presentation.theme import current_colors


class MainWindow(QMainWindow):
    def __init__(
        self, controller: DesktopController, profiles: ProfileController | None = None
    ) -> None:
        super().__init__()
        self._controller = controller
        self.hide_on_close = False
        self._sync_confirmation = SyncConfirmation()
        self.setWindowTitle("DevFlow")
        self.resize(984, 720)
        self.setMinimumSize(780, 570)
        # The one native title-bar refinement available without bridging
        # to AppKit directly (Stage N.3 investigated that bridge for
        # vibrancy; the user rejected production use of it, and this
        # stage's restrictions keep title-bar work to supported Qt APIs
        # only) - a no-op today since this window has no QToolBar, but
        # correct/forward-looking if one is ever added.
        self.setUnifiedTitleAndToolBarOnMac(True)

        workspace = QWidget()
        workspace.setObjectName("workspace")
        layout = QHBoxLayout(workspace)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(workspace)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(210)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(18, 26, 18, 14)
        sidebar_layout.setSpacing(18)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        self.brand_icon = QLabel()
        self.brand_icon.setPixmap(mark_icon(self._icon_color(), size=18).pixmap(18, 18))
        brand_row.addWidget(self.brand_icon)
        brand_row.addWidget(label("DevFlow", name="brand"))
        brand_row.addStretch()
        sidebar_layout.addLayout(brand_row)
        self.navigation = QListWidget()
        self.navigation.setAccessibleName("Navigation")
        self.navigation.setObjectName("navigation")
        entries = [
            ("Dashboard", dashboard_icon),
            ("Run history", history_icon),
            ("Settings", settings_icon),
        ]
        if controller.remote is not None:
            entries[1:1] = [
                ("Containers", containers_icon),
                ("Logs", logs_icon),
            ]
        self._navigation_icon_factories = entries
        for title, factory in entries:
            self.navigation.addItem(QListWidgetItem(factory(self._icon_color()), title))
        sidebar_layout.addWidget(self.navigation, 1)
        layout.addWidget(sidebar)

        self.dashboard = Dashboard()
        self.history = HistoryPage()
        self.settings = SettingsPage(controller.sync.configuration_path, profiles)
        self._pages = QStackedWidget()
        pages = [self.dashboard, self.history, self.settings]
        if controller.remote is not None:
            remote = controller.remote
            self.containers = ContainersPage(remote)
            self.logs = LogsPage(remote)
            pages[1:1] = [self.containers, self.logs]
        for widget in pages:
            self._pages.addWidget(widget)
        main = QVBoxLayout()
        main.setSpacing(0)
        main.addWidget(self._pages, 1)
        layout.addLayout(main, 1)
        if controller.remote is not None:
            footer = QHBoxLayout()
            footer.setContentsMargins(28, 0, 28, 12)
            self.remote_operation = label("", role="muted", wrap=True)
            self.cancel_remote = QPushButton("Cancel remote observation")
            self.cancel_remote.clicked.connect(controller.remote.cancel_operation)
            self.cancel_remote.hide()
            footer.addWidget(self.remote_operation, 1)
            footer.addWidget(self.cancel_remote)
            main.addLayout(footer)
            controller.remote.changed.connect(self._show_remote)
            self._show_remote()
        self.navigation.currentRowChanged.connect(self._pages.setCurrentIndex)
        self.navigation.setCurrentRow(0)

        self.dashboard.project_selected.connect(controller.select_project)
        self.dashboard.environment_selected.connect(controller.select_environment)
        self.dashboard.run_requested.connect(self.request_sync)
        self.dashboard.cancel_requested.connect(controller.cancel_sync)
        self.dashboard.acknowledge_sync_requested.connect(controller.acknowledge_sync)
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

        QApplication.instance().styleHints().colorSchemeChanged.connect(
            self._refresh_navigation_icons
        )

    def _icon_color(self) -> str:
        """The current theme's text color, so sidebar navigation icons -
        painted to fixed-color pixmaps outside the stylesheet - read as
        primary chrome rather than secondary, matching the compact widget's
        `_tile_icon_color` convention."""
        app = QApplication.instance()
        return current_colors(app).text if app is not None else "#1D1D1F"

    def _refresh_navigation_icons(self) -> None:
        """Sidebar icons are rendered to fixed-color pixmaps, so they do not
        repaint on their own when the system appearance flips - this keeps
        them in lockstep with `colorSchemeChanged`, mirroring the compact
        widget's `_refresh_icon_colors`."""
        color = self._icon_color()
        self.brand_icon.setPixmap(mark_icon(color, size=18).pixmap(18, 18))
        for row, (_, factory) in enumerate(self._navigation_icon_factories):
            self.navigation.item(row).setIcon(factory(color))

    def confirmation_sources(self) -> tuple[object, ...]:
        """Confirmation-dialog owners a profile switch must check before
        proceeding - exposed so ProfileController never reaches into this
        window's internals directly."""
        sources: tuple[object, ...] = (self._sync_confirmation,)
        if self._controller.remote is not None:
            sources += (self.containers.confirmation_source(),)
        return sources

    def restore(self) -> None:
        if self._controller.quitting or self._controller.switching:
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

    def open_history(self) -> None:
        self.navigation.setCurrentRow(self._pages.indexOf(self.history))
        self.restore()

    def open_containers(self) -> None:
        if self._controller.remote is not None:
            self.navigation.setCurrentRow(self._pages.indexOf(self.containers))
            self.restore()

    def open_logs(self) -> None:
        if self._controller.remote is not None:
            self.navigation.setCurrentRow(self._pages.indexOf(self.logs))
            self.restore()

    def request_sync(self) -> None:
        if self._sync_confirmation.active:
            return
        target = self._controller.sync_target()
        if target is not None and target.workflow.destructive:
            self.restore()
        self._sync_confirmation.request(self._controller, self)

    def _show_selection(self) -> None:
        self.dashboard.show_selection(self._controller)
        if remote := self._controller.remote:
            remote.select(
                self._controller.config,
                self._controller.project,
                self._controller.environment,
            )

    def _show_remote(self) -> None:
        remote = self._controller.remote
        if remote is None:
            return
        self.dashboard.show_remote(remote)
        operation = remote.service.latest_operation
        self.remote_operation.setText(operation_text(remote))
        self.remote_operation.setVisible(operation is not None)
        self.cancel_remote.setVisible(
            bool(
                operation
                and operation.status is OperationStatus.RUNNING
                and not remote.closing
            )
        )
        self.cancel_remote.setEnabled(bool(operation and not operation.cancelling))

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
            # `show_controls` recomputes the status dot's text+role (not
            # just its text) and the run/cancel button state together -
            # a correct, idempotent superset of what this used to do by
            # reaching into `dashboard.status`/`dashboard.cancel_button`
            # directly. That direct access stopped working the moment
            # `dashboard.status` became a status_dot composite widget
            # instead of a plain QLabel (no `.setText()`) - a latent
            # crash-on-active-run bug no existing test exercised until
            # this stage's correction pass caught it.
            self.dashboard.show_controls(self._controller)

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
