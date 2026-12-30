"""DEV-027 regression: `ProfilePanel`'s controls were built onto a `QFrame`
("card") that was never attached to the panel itself, so the widget added to
the real Settings page was visible but zero-height and empty - every existing
test constructed `ProfileController` or `SettingsPage` in isolation and never
checked actual rendered geometry through the real `MainWindow`/`MenuBar`
wiring `bootstrap.run_desktop()` builds, so the gap went uncaught. These
tests build that same production object graph and assert real, non-zero
layout/geometry, not just object-tree presence."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.sync import SyncService
from devflow.domain.configuration import LocalCommand
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation.controller import DesktopController
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.profile_pages import ProfilePanel
from devflow.presentation.tray import MenuBar
from devflow.presentation.window import MainWindow
from devflow.workflows.local_sync import LocalSyncWorkflow

EXAMPLE = Path(__file__).parents[1] / "examples" / "config.example.yaml"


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


class FakeGit:
    async def status(self, directory: Path) -> GitStatus:
        return GitStatus("main", 0, 0, 0)


class FakeLauncher:
    async def request_open(self, request: LaunchRequest) -> None:
        pass


class FakeCommand:
    async def execute(
        self,
        command: LocalCommand,
        *,
        directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> CommandResult:
        return CommandResult(CommandStatus.SUCCEEDED)


def build_production_wiring(
    directory: Path, registry_path: Path
) -> tuple[DesktopController, ProfileController, MainWindow, MenuBar]:
    """Mirrors `bootstrap.run_desktop()`'s own construction order exactly
    (minus the optional `RemoteController`, which this bug is independent
    of): `DesktopController` -> `ProfileController` -> `MainWindow` ->
    `MenuBar`, against a real data directory with no config.yaml and a
    registry that does not exist yet."""
    config = directory / "config.yaml"
    sync_service = SyncService(
        YamlConfiguration(config),
        SQLiteRunHistory(directory / "history.sqlite3"),
        LocalSyncWorkflow(FakeCommand()),
    )
    tools = DeveloperTools(FakeGit(), FakeLauncher(), directory)
    controller = DesktopController(sync_service, tools)
    profiles = ProfileController(registry_path, directory, controller)
    window = MainWindow(controller, profiles)
    tray = MenuBar(controller, profiles)
    tray.settings_requested.connect(window.open_settings)
    return controller, profiles, window, tray


def test_manage_profiles_menu_action_exists_when_no_config_and_no_registry(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    directory = tmp_path / "data"
    directory.mkdir()
    registry_path = tmp_path / "registry-home" / "registry.json"
    assert not (directory / "config.yaml").exists()
    assert not registry_path.exists()

    _, _, _, tray = build_production_wiring(directory, registry_path)

    assert tray.manage_profiles_action is not None
    assert tray.manage_profiles_action.text() == "Manage Profiles…"


def test_manage_profiles_action_navigates_to_a_visibly_rendered_profile_panel(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """The actual bug: clicking "Manage Profiles..." correctly navigated to
    the Settings page, but the embedded `ProfilePanel` rendered with zero
    height and no visible controls, because its content frame was never
    attached to the panel widget itself."""
    directory = tmp_path / "data"
    directory.mkdir()
    registry_path = tmp_path / "registry-home" / "registry.json"

    _, _, window, tray = build_production_wiring(directory, registry_path)

    window.show()
    tray.manage_profiles_action.trigger()
    QApplication.processEvents()

    assert window._pages.currentWidget() is window.settings

    panel = window.settings.findChild(ProfilePanel)
    assert panel is not None, "ProfilePanel must be present in the Settings page"
    assert panel.layout() is not None, (
        "ProfilePanel's content frame was never attached to the panel itself"
    )
    assert panel.height() > 0, "ProfilePanel rendered with zero height"
    assert panel.isVisibleTo(window)

    for control in (
        panel.register_button,
        panel.rename_button,
        panel.remove_button,
        panel.prefer_button,
        panel.clear_prefer_button,
        panel.switch_button,
        panel.current_label,
    ):
        assert control.isVisibleTo(window), f"{control} is not visible"

    # Stage E: an empty registry shows a compact explanatory state instead
    # of a blank list - the list itself is correctly hidden, not missing.
    assert not panel.list.isVisibleTo(window)
    assert panel.empty_state.isVisibleTo(window)

    assert panel.register_button.isEnabled()
    assert "not registered" in panel.current_label.text()


def test_profile_management_remains_accessible_after_registering_a_profile(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Covers the brief's requirement that profile management stays
    reachable and correctly rendered once a profile has actually been
    registered through the real controller, not just in the empty-registry
    state."""
    directory = tmp_path / "data"
    directory.mkdir()
    registry_path = tmp_path / "registry-home" / "registry.json"
    other_profile = tmp_path / "profiles" / "other"
    other_profile.mkdir(parents=True)
    (other_profile / "config.yaml").write_text(EXAMPLE.read_text())

    _, profiles, window, tray = build_production_wiring(directory, registry_path)

    error = profiles.register(other_profile, "Other profile")
    assert not error

    window.show()
    tray.manage_profiles_action.trigger()
    QApplication.processEvents()

    panel = window.settings.findChild(ProfilePanel)
    assert panel.height() > 0
    assert panel.list.count() == 1
    assert panel.isVisibleTo(window)
