import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.sync import SyncService
from devflow.domain.configuration import LocalCommand
from devflow.domain.runs import RunStatus
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation.controller import DesktopController
from devflow.presentation.tray import MenuBar
from devflow.presentation.window import MainWindow
from devflow.workflows.local_sync import LocalSyncWorkflow

EXAMPLE = Path(__file__).parents[1] / "examples" / "config.example.yaml"


class ControlledCommand:
    def __init__(self) -> None:
        self.targets: list[tuple[str, ...]] = []
        self.ready = asyncio.Event()

    async def execute(
        self,
        command: LocalCommand,
        *,
        directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> CommandResult:
        self.targets.append(command.args)
        self.ready.set()
        await cancel.wait()
        return CommandResult(CommandStatus.CANCELLED)


class DeferredGit:
    def __init__(self) -> None:
        self.calls: list[Path] = []
        self.release_first = asyncio.Event()

    async def status(self, directory: Path) -> GitStatus:
        self.calls.append(directory)
        if len(self.calls) == 1:
            await self.release_first.wait()
        return GitStatus(directory.name, 0, 0, 0)


class FakeLauncher:
    async def request_open(self, request: LaunchRequest) -> None:
        pass


@pytest.fixture
def qt_loop(monkeypatch: pytest.MonkeyPatch) -> Iterator[QEventLoop]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    try:
        with loop:
            yield loop
    finally:
        asyncio.set_event_loop(None)


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.02)


def make_controller(
    tmp_path: Path, command: ControlledCommand, git: DeferredGit
) -> DesktopController:
    config = tmp_path / "config.yaml"
    contents = EXAMPLE.read_text().replace(
        "\nworkflows:",
        """  - id: second
    name: Second project
    directory: ./second-project
    environments:
      - id: second-env
        name: Second environment
        sync_workflow: sync-demo
  - id: inactive-client
    name: Inactive client
    directory: ./inactive-project
    environments:
      - id: inactive-env
        name: Inactive environment
        sync_workflow: sync-inactive

workflows:
  - id: sync-inactive
    name: Not yet activated
    step:
      type: local_command
      command:
        executable: /bin/sh
        args: [./sync_fixture.sh, success]""",
    )
    config.write_text(contents)
    sync = SyncService(
        YamlConfiguration(config),
        SQLiteRunHistory(tmp_path / "history.sqlite3"),
        LocalSyncWorkflow(command),
    )
    return DesktopController(sync, DeveloperTools(git, FakeLauncher(), tmp_path))


def test_menu_and_dashboard_share_selection_execution_and_shutdown(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command, DeferredGit())
        window = MainWindow(controller)
        tray = MenuBar(controller)
        tray.run_requested.connect(window.request_sync)
        tray.open_requested.connect(window.restore)
        tray.settings_requested.connect(window.open_settings)
        window.hide_on_close = True
        window.show()
        controller.load_configuration()
        await until(lambda: controller.can_run)
        assert tray.icon().isMask()
        assert tray.target.text() == "Sample Studio / Sandbox"

        cancellation = window.dashboard.environment.findData("cancellation")
        window.dashboard.environment.setCurrentIndex(cancellation)
        assert tray.target.text() == "Sample Studio / Cancellation demo"
        tray.run_action.trigger()
        await asyncio.wait_for(command.ready.wait(), 2)
        assert controller.run is not None
        original = controller.run
        window.dashboard.run_requested.emit()
        assert controller.run is original
        assert command.targets == [("./sync_fixture.sh", "cancellation")]

        window.dashboard.project.setCurrentIndex(
            window.dashboard.project.findData("second")
        )
        assert tray.target.text() == "Second project / Second environment"
        assert controller.can_cancel and not controller.can_run
        assert "Sample Studio / Cancellation demo" in tray.status.text()
        window.close()
        assert not window.isVisible()
        assert controller.can_cancel and not controller.quitting
        tray.cancel_action.trigger()
        await until(lambda: controller.can_run)
        assert original.run.status is RunStatus.CANCELLED
        assert (
            original.run.project_id == "studio"
            and original.run.environment_id == "cancellation"
        )

        tray.settings_action.trigger()
        assert (
            window.isVisible() and window.navigation.currentItem().text() == "Settings"
        )
        command.ready.clear()
        window.dashboard.run_requested.emit()
        await asyncio.wait_for(command.ready.wait(), 2)
        assert controller.run is not None and controller.run is not original
        tray.quit_action.trigger()
        await asyncio.wait_for(controller.stopped.wait(), 2)
        assert controller.history[0].status is RunStatus.CANCELLED
        window.hide()

    qt_loop.run_until_complete(test())


def test_tray_exposes_launchers_and_clear_window_action(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        from devflow.domain.configuration import LaunchKind

        controller = make_controller(tmp_path, ControlledCommand(), DeferredGit())
        tray = MenuBar(controller)
        controller.load_configuration()
        await until(lambda: controller.can_run)

        assert tray.open_action.text() == "Open DevFlow Window"
        assert {action.text() for action in tray.launch_actions.values()} == {
            "Open in PyCharm",
            "Open in TablePlus",
            "Open in Finder",
            "Open in Terminal",
        }
        # TablePlus is launchable generically even without a configured connection.
        assert tray.launch_actions[LaunchKind.TABLEPLUS].isEnabled()
        assert tray.launch_actions[LaunchKind.FINDER].isEnabled()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_dashboard_shows_repository_path_and_environment_distinctly(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand(), DeferredGit())
        window = MainWindow(controller)
        window.show()
        controller.load_configuration()
        await until(lambda: controller.can_run)

        assert window.dashboard.project_info.isVisible()
        text = window.dashboard.project_info.text()
        assert "Repository:" in text and "sample-project" in text
        assert "Environment: Sandbox" in text and "No remote configured" in text

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_dashboard_explains_unavailable_launchers_and_sync(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        from devflow.domain.configuration import LaunchKind

        controller = make_controller(tmp_path, ControlledCommand(), DeferredGit())
        window = MainWindow(controller)
        window.show()
        controller.load_configuration()
        await until(lambda: controller.can_run)

        # TablePlus is enabled but is clearly marked as an application-only launch.
        button = window.dashboard.launch_buttons[LaunchKind.TABLEPLUS]
        assert button.isEnabled()
        assert "TablePlus only" in button.toolTip()
        assert "TablePlus" in window.dashboard.launch_notes.text()

        controller.select_project("second")
        window.dashboard.show_controls(controller)
        assert not window.dashboard.run_reason.isVisible()
        assert window.dashboard.run_button.isEnabled()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_inactive_workflow_is_unavailable_with_an_accurate_reason(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand(), DeferredGit())
        window = MainWindow(controller)
        window.show()
        controller.load_configuration()
        await until(lambda: controller.can_run)

        controller.select_project("inactive-client")
        window.dashboard.show_controls(controller)
        assert not controller.can_run
        assert controller.sync_reason == "Sync is not yet activated for this workflow."
        assert window.dashboard.run_reason.isVisible()
        assert window.dashboard.run_reason.text() == controller.sync_reason
        assert not window.dashboard.run_button.isEnabled()

        # A click cannot dispatch anything: there is no sync target to start.
        assert controller.sync_target() is None
        window.request_sync()
        assert controller.run is None

        # The active client is unaffected.
        controller.select_project("studio")
        window.dashboard.show_controls(controller)
        assert controller.can_run and controller.sync_reason == ""

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_switching_to_an_inactive_client_blocks_a_previously_captured_sync_target(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command, DeferredGit())
        controller.load_configuration()
        await until(lambda: controller.can_run)

        # Capture a valid target while the active client is selected, as the
        # UI does between opening a confirmation dialog and the user's reply.
        captured = controller.sync_target()
        assert captured is not None

        controller.select_project("inactive-client")
        controller.start_sync(captured)
        assert controller.run is None
        assert command.targets == []

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_pages_are_scrollable_and_window_resizes_to_minimum_without_error(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        from PySide6.QtWidgets import QScrollArea

        controller = make_controller(tmp_path, ControlledCommand(), DeferredGit())
        window = MainWindow(controller)
        controller.load_configuration()
        await until(lambda: controller.can_run)

        assert window.dashboard.findChild(QScrollArea, "pageScroll") is not None
        window.resize(window.minimumWidth(), window.minimumHeight())
        assert window.size().width() == window.minimumWidth()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_git_refresh_debounces_and_discards_stale_results(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        reader = DeferredGit()
        controller = make_controller(tmp_path, ControlledCommand(), reader)
        published: list[str] = []

        def observe() -> None:
            if controller.git and controller.git.branch:
                published.append(controller.git.branch)

        controller.git_changed.connect(observe)
        controller.load_configuration()
        await until(lambda: controller.can_run)
        await until(lambda: len(reader.calls) == 1)
        controller.select_project("second")
        for _ in range(4):
            controller.refresh_git()
        reader.release_first.set()
        await until(lambda: published == ["second-project"])
        assert [path.name for path in reader.calls] == [
            "sample-project",
            "second-project",
        ]
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())
