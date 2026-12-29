import asyncio

from PySide6.QtWidgets import QApplication, QMessageBox
from qasync import QEventLoop

from devflow.application.sync import SyncService
from devflow.integrations.local_command import AsyncLocalCommand
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.location import (
    DataDirectoryBusy,
    data_directory,
    lock_data_directory,
)
from devflow.presentation.theme import apply_theme
from devflow.presentation.window import MainWindow
from devflow.workflows.local_sync import LocalSyncWorkflow


def launch() -> int:
    app = QApplication([])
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
            loop = QEventLoop(app)
            asyncio.set_event_loop(loop)
            try:
                with loop:
                    loop.run_until_complete(show_window(service))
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


async def show_window(service: SyncService) -> None:
    window = MainWindow(service)
    window.show()
    window.reload_configuration()
    await window.closed.wait()
