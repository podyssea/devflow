import asyncio
from collections.abc import Callable

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.integrations.compose import DockerCompose
from devflow.integrations.git_status import LocalGitStatus
from devflow.integrations.local_command import AsyncLocalCommand
from devflow.integrations.macos_launch import MacOSLauncher
from devflow.integrations.ssh import AsyncSSHTransport
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.keychain import MacKeychain
from devflow.persistence.location import (
    DataDirectoryBusy,
    data_directory,
    lock_data_directory,
)
from devflow.persistence.remote_audit import SQLiteRemoteAudit
from devflow.persistence.widget_state import load_widget_state
from devflow.presentation.compact_widget import CompactWidget, default_state
from devflow.presentation.controller import DesktopController
from devflow.presentation.remote_controller import RemoteController
from devflow.presentation.theme import apply_theme
from devflow.presentation.tray import MenuBar
from devflow.presentation.window import MainWindow
from devflow.workflows.local_sync import LocalSyncWorkflow


class DevFlowApplication(QApplication):
    on_quit: Callable[[], None] | None = None

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Quit and self.on_quit is not None:
            self.on_quit()
            return True
        return super().event(event)


def launch() -> int:
    app = DevFlowApplication([])
    app.setApplicationName("DevFlow")
    app.setQuitOnLastWindowClosed(False)
    app.styleHints().colorSchemeChanged.connect(lambda _: apply_theme(app))
    apply_theme(app)

    try:
        directory = data_directory()
        with lock_data_directory(directory):
            service = SyncService(
                YamlConfiguration(directory / "config.yaml"),
                SQLiteRunHistory(directory / "history.sqlite3"),
                LocalSyncWorkflow(AsyncLocalCommand()),
            )
            tools = DeveloperTools(LocalGitStatus(), MacOSLauncher(), directory)
            loop = QEventLoop(app)
            asyncio.set_event_loop(loop)
            try:
                with loop:
                    loop.run_until_complete(run_desktop(app, service, tools))
            finally:
                asyncio.set_event_loop(None)
    except DataDirectoryBusy as error:
        QMessageBox.warning(None, "DevFlow", str(error))
        return 1
    except OSError:
        QMessageBox.critical(
            None, "DevFlow", "Could not open the application data directory."
        )
        return 1
    return 0


async def run_desktop(
    app: DevFlowApplication, service: SyncService, tools: DeveloperTools
) -> None:
    directory = service.configuration_path.parent
    compose = DockerCompose()
    remote = RemoteController(
        RemoteService(
            AsyncSSHTransport(MacKeychain()),
            compose,
            compose,
            SQLiteRemoteAudit(directory / "history.sqlite3"),
        ),
        directory,
    )
    await remote.initialize()
    controller = DesktopController(service, tools, remote)
    window = MainWindow(controller)
    tray = MenuBar(controller)
    # "Open DevFlow Window" is the only path to the full application; the
    # tray icon's own click/activation restores the widget instead (DEV-015:
    # the widget is primary, the full window is opened only explicitly).
    tray.open_requested.connect(window.restore)
    tray.settings_requested.connect(window.open_settings)
    tray.run_requested.connect(window.request_sync)

    state_path = directory / "widget_state.json"
    state = load_widget_state(state_path) or default_state()
    widget = CompactWidget(controller, state_path)
    widget.apply_state(state)
    widget.open_requested.connect(window.restore)
    widget.settings_requested.connect(window.open_settings)
    widget.history_requested.connect(window.open_history)
    widget.logs_requested.connect(window.open_logs)
    widget.visibility_changed.connect(tray.set_widget_visible)
    tray.widget_toggled.connect(widget.setVisible)
    tray.widget_restore_requested.connect(widget.restore)
    tray.set_widget_visible(state.visible)

    if tray.isSystemTrayAvailable():
        tray.show()
        window.hide_on_close = True
    app.on_quit = controller.request_quit
    # A fresh launch shows the widget only; the full window stays hidden
    # until explicitly opened (tray action, widget's "Expand full app", or
    # a deep link), and `hide_on_close` keeps it available via the tray
    # once shown.
    if state.visible:
        widget.show()
    controller.load_configuration()
    try:
        await controller.stopped.wait()
    finally:
        app.on_quit = None
        tray.hide()
        widget.hide()
        window.hide()
