import asyncio

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from devflow.application.contracts import ConfigurationError, HistoryError
from devflow.application.sync import ActiveRun, SyncError, SyncService
from devflow.presentation.components import label
from devflow.presentation.dashboard import Dashboard
from devflow.presentation.pages import HistoryPage, SettingsPage


class MainWindow(QMainWindow):
    def __init__(self, service: SyncService) -> None:
        super().__init__()
        self.setWindowTitle("DevFlow")
        self.resize(984, 660)
        self.setMinimumSize(740, 520)
        self._service = service
        self.closed = asyncio.Event()
        self._closing = False
        self._can_close = False
        self._history_ready = False
        self._loading: asyncio.Task[None] | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._run: ActiveRun | None = None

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
        navigation = QListWidget()
        navigation.setAccessibleName("Navigation")
        navigation.setObjectName("navigation")
        navigation.addItems(("Dashboard", "Run history", "Settings"))
        sidebar_layout.addWidget(navigation, 1)
        layout.addWidget(sidebar)

        self.dashboard = Dashboard()
        self.history = HistoryPage()
        self.settings = SettingsPage(service.configuration_path)
        pages = QStackedWidget()
        for widget in (self.dashboard, self.history, self.settings):
            pages.addWidget(widget)
        layout.addWidget(pages, 1)
        navigation.currentRowChanged.connect(pages.setCurrentIndex)
        navigation.setCurrentRow(0)

        self.dashboard.run_requested.connect(self._start_sync)
        self.dashboard.cancel_requested.connect(self._cancel_sync)
        self.settings.reload_requested.connect(self.reload_configuration)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._show_run)

        quit_action = self.menuBar().addMenu("DevFlow").addAction("Quit DevFlow")
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)

    def reload_configuration(self) -> None:
        if self._closing or (self._loading and not self._loading.done()):
            return
        self._loading = asyncio.create_task(self._load())

    async def _load(self) -> None:
        self.settings.reload_button.setEnabled(False)
        self.dashboard.set_busy(True)
        config_error = ""
        history_error = ""
        try:
            if not self._history_ready:
                await self._service.initialize_history()
                self._history_ready = True
            await self._refresh_history()
        except HistoryError as error:
            history_error = str(error)

        try:
            config = await self._service.load_configuration()
        except ConfigurationError as error:
            config = None
            config_error = str(error)
        self.dashboard.configure(config if self._history_ready else None)
        self.dashboard.set_message(
            "\n".join(filter(None, (config_error, history_error)))
        )
        self.settings.result.setText(
            config_error or "Configuration loaded · schema version 1"
        )
        self.dashboard.set_busy(False)
        self.settings.reload_button.setEnabled(True)

    async def _refresh_history(self) -> None:
        self.history.set_runs(await self._service.recent_runs())

    def _start_sync(self) -> None:
        try:
            target = self._service.target(
                self.dashboard.project.currentData(),
                self.dashboard.environment.currentData(),
            )
            confirmed = False
            if target.workflow.destructive:
                dialog = QMessageBox(self)
                dialog.setWindowTitle("Confirm destructive sync")
                dialog.setTextFormat(self.dashboard.message.textFormat())
                dialog.setText(
                    f"Run {target.workflow.name} for "
                    f"{self.dashboard.project.currentText()} / "
                    f"{self.dashboard.environment.currentText()}?"
                )
                dialog.setStandardButtons(
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                dialog.setDefaultButton(QMessageBox.StandardButton.No)
                confirmed = dialog.exec() == QMessageBox.StandardButton.Yes
                if not confirmed:
                    return
            self._run = self._service.start_sync(target, confirmed=confirmed)
        except SyncError as error:
            self.dashboard.set_message(str(error))
            return

        self.settings.reload_button.setEnabled(False)
        self.dashboard.set_message("")
        self.dashboard.reset_output()
        self.dashboard.set_busy(True)
        self._show_run()
        self._timer.start()
        self._watcher = asyncio.create_task(self._watch_run(self._run))

    def _cancel_sync(self) -> None:
        if self._run is not None:
            self._run.cancel()
            self._show_run()

    def _show_run(self) -> None:
        if self._run is not None:
            self.dashboard.show_run(self._run)

    async def _watch_run(self, handle: ActiveRun) -> None:
        try:
            await handle.wait()
            self._show_run()
            await self._refresh_history()
        except HistoryError as error:
            self._show_run()
            self.dashboard.set_message(str(error))
            self.dashboard.status.setText("History error")
        finally:
            self._timer.stop()
            self.dashboard.set_busy(self._closing)
            self.settings.reload_button.setEnabled(not self._closing)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._can_close:
            event.accept()
            return
        event.ignore()
        if not self._closing:
            self._closing = True
            asyncio.create_task(self._shutdown())

    async def _shutdown(self) -> None:
        self.dashboard.set_busy(True)
        self.settings.reload_button.setEnabled(False)
        await self._service.shutdown()
        await asyncio.gather(
            *(task for task in (self._loading, self._watcher) if task is not None),
            return_exceptions=True,
        )
        self._can_close = True
        self.close()
        self.closed.set()
