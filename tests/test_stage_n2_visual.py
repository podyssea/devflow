"""DevFlow Native macOS Redesign - Stage N.2 regression tests.

Focused coverage for the compact widget's structural redesign onto the
Stage N.1 foundation: toolbarControl-based launcher tiles and header
chrome, status_dot wiring for sync/git/remote state, the remote section's
client-name-free identity line, the reduced separator count, and
Start/Stop/Restart's continued independence (never a persistent
segmented selection). Dimensions, animation, and docking are Stage E/
Graphite territory and untouched here - see test_stage_e_visual.py and
test_graphite_visual.py.
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFrame, QPushButton
from qasync import QEventLoop

import devflow.presentation.theme as theme_module
from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.domain.remote import ConnectionState, Instance, Snapshot, SSHSettings
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation.compact_widget import (
    CompactWidget,
    _environment_only_label,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.remote_controller import RemoteController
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


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.02)


class FakeGit:
    async def status(self, directory: Path) -> GitStatus:
        return GitStatus("main", 0, 0, 0)


class FakeLauncher:
    async def request_open(self, request: LaunchRequest) -> None:
        pass


class FakeCommand:
    async def execute(
        self,
        command,
        *,
        directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> CommandResult:
        return CommandResult(CommandStatus.SUCCEEDED)


def make_controller(tmp_path: Path, *, remote=None) -> DesktopController:
    config = tmp_path / "config.yaml"
    config.write_text(EXAMPLE.read_text())
    sync = SyncService(
        YamlConfiguration(config),
        SQLiteRunHistory(tmp_path / "history.sqlite3"),
        LocalSyncWorkflow(FakeCommand()),
    )
    tools = DeveloperTools(FakeGit(), FakeLauncher(), tmp_path)
    return DesktopController(sync, tools, remote)


# ---- _environment_only_label (pure helper) ---------------------------------


def test_environment_only_label_drops_the_client_name() -> None:
    assert _environment_only_label("Acme Corp / Production") == "Production"


def test_environment_only_label_falls_back_to_full_label_without_separator() -> None:
    # Never drops information if the assumed "client / environment" shape
    # isn't there - worst case is the old, fully-informative text, never a
    # wrong or blank one.
    assert _environment_only_label("Production") == "Production"


# ---- toolbarControl: launcher tiles + header chrome ------------------------


def test_header_chrome_buttons_use_toolbar_control(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    for button in (widget.pin_button, widget.mode_button, widget.expand_button):
        assert button.objectName() == "toolbarControl"


def test_toolbar_control_disabled_rule_uses_muted_not_border(
    qt_loop: QEventLoop,
) -> None:
    """Stage N.1 shipped `toolbarControl:disabled` using `colors.border`
    (~1.3:1 contrast - meant for hairline separators, not text). Stage N.2
    wires the first real disabled toolbarControl (launcher tiles) and
    corrects this to `colors.muted` (>=4.5:1). Guards against the
    regression silently coming back."""
    app = QApplication.instance()
    theme_module.apply_theme(app)
    sheet = app.styleSheet()
    disabled_rule_start = sheet.index("QToolButton#toolbarControl:disabled")
    disabled_rule = sheet[disabled_rule_start : disabled_rule_start + 120]
    colors = theme_module.current_colors(app)
    assert colors.muted in disabled_rule
    assert colors.border not in disabled_rule


def test_toolbar_control_has_a_visible_focus_rule(qt_loop: QEventLoop) -> None:
    app = QApplication.instance()
    theme_module.apply_theme(app)
    assert "QToolButton#toolbarControl:focus" in app.styleSheet()


def test_launcher_tile_keyboard_focus_is_reachable(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """The "offscreen" QPA plugin used for automated tests does not model
    real window activation (`raise_()`/`activateWindow()` are documented
    no-ops there), so `hasFocus()` after a synchronous `setFocus()` call
    is not a reliable signal in this environment - confirmed by direct
    experimentation, not assumed. `focusPolicy()` is: it is what makes a
    control Tab-reachable at all, independent of activation. The actual
    rendered focus ring (not just reachability) was additionally verified
    via a real offscreen screenshot in the Stage N.2 native verification
    pass, where `hasFocus()` did register True end-to-end."""
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    for button in widget.launch_buttons.values():
        assert button.focusPolicy() == Qt.FocusPolicy.StrongFocus


# ---- status_dot wiring: sync + git -----------------------------------------


def test_sync_status_is_a_status_dot(qt_loop: QEventLoop, tmp_path: Path) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    assert widget.sync_status.text_label.text()
    assert hasattr(widget.sync_status, "dot")


def test_git_status_is_a_status_dot(qt_loop: QEventLoop, tmp_path: Path) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        controller.select_project(controller.config.projects[0].id)
        await until(lambda: controller.git is not None)
        assert widget.git_status.text_label.text() == "Clean"
        assert widget.git_status.dot.property("role") == "success"
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


# ---- footer icons -----------------------------------------------------------


def test_footer_buttons_have_icons(qt_loop: QEventLoop, tmp_path: Path) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    assert not widget.history_button.icon().isNull()
    assert not widget.settings_button.icon().isNull()


# ---- reduced separators -----------------------------------------------------


def test_divider_count_is_reduced(qt_loop: QEventLoop, tmp_path: Path) -> None:
    """Stage N.2 cut the compact widget from 5 hairline separators to 2
    (below the header, above the footer) plus the collapsed-row's own
    (always present regardless of mode, animation-sensitive, untouched) -
    3 total - relying on whitespace/typography for the rest, per the
    macos-design skill ("hierarchy via whitespace... not borders")."""
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    dividers = [
        child
        for child in widget.findChildren(QFrame)
        if child.objectName() == "widgetDivider"
    ]
    assert len(dividers) == 3


# ---- Start/Stop/Restart independence ---------------------------------------


class Connection:
    identity = "fixture-host"


class Transport:
    def __init__(self) -> None:
        self.connection = Connection()
        self.connected: set[str] = set()

    def state(self, settings: SSHSettings) -> ConnectionState:
        return (
            ConnectionState.CONNECTED
            if settings.hostname in self.connected
            else ConnectionState.DISCONNECTED
        )

    async def connect(self, settings: SSHSettings):
        self.connected.add(settings.hostname)
        return self.connection

    async def disconnect(self, settings: SSHSettings) -> None:
        self.connected.discard(settings.hostname)

    async def shutdown(self) -> None:
        self.connected.clear()


class Provider:
    async def status(self, target, connection) -> Snapshot:
        return Snapshot(
            ("api",),
            (Instance("api", "api-1", "running", container_id="c1"),),
            datetime.now(UTC),
            "fixture-daemon",
        )

    async def foreign_running_containers(self, target, connection) -> tuple:
        return ()

    async def conflicting_networks(self, target, connection) -> tuple:
        return ()

    async def mutate(
        self, target, connection, action, service, *, expected_daemon=None
    ):
        pass

    async def logs(self, target, connection, service, consume) -> None:
        await asyncio.Event().wait()


class Audit:
    async def recover(self) -> list:
        return []

    async def record(self, values: tuple, **identity) -> None:
        pass

    async def acknowledge(self, receipt) -> None:
        pass


REMOTE_CONFIG = """schema_version: 1

projects:
  - id: studio
    name: Sample Studio
    directory: .
    environments:
      - id: sandbox
        name: Sandbox
        sync_workflow: sync-demo
        ssh:
          hostname: remote.example
          username: fixture
          known_hosts: known_hosts
        compose:
          directory: /opt/studio/docker
          files: ["docker-compose.yml"]
          project_name: studio

workflows:
  - id: sync-demo
    name: Simulate sync
    active: true
    step:
      type: local_command
      command:
        executable: /bin/sh
        args: [./sync_fixture.sh, success]
        timeout_seconds: 10
"""


def make_remote_controller(tmp_path: Path) -> RemoteController:
    provider = Provider()
    service = RemoteService(Transport(), provider, provider, Audit())
    return RemoteController(service, tmp_path)


def test_remote_actions_are_independent_non_checkable_buttons(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Visually grouped is fine; behaving like a persistent segmented
    selection (checkable, exclusive) is the one thing N.1/N.2 explicitly
    forbid for Start/Stop/Restart."""
    remote = make_remote_controller(tmp_path)
    controller = make_controller(tmp_path, remote=remote)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    for button in (widget.start_button, widget.stop_button, widget.restart_button):
        assert isinstance(button, QPushButton)
        assert not button.isCheckable()


def test_remote_identity_omits_client_name_and_status_is_separate(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        (tmp_path / "config.yaml").write_text(REMOTE_CONFIG)
        remote = make_remote_controller(tmp_path)
        await remote.service.initialize()
        sync = SyncService(
            YamlConfiguration(tmp_path / "config.yaml"),
            SQLiteRunHistory(tmp_path / "history.sqlite3"),
            LocalSyncWorkflow(FakeCommand()),
        )
        tools = DeveloperTools(FakeGit(), FakeLauncher(), tmp_path)
        controller = DesktopController(sync, tools, remote)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        controller.select_project("studio")
        remote.select(controller.config, controller.project, controller.environment)
        remote.refresh()
        await until(lambda: remote.target in remote.service.snapshots)
        widget._show_remote()

        # "Sample Studio / Sandbox" is the full label - the identity line
        # must show only "Sandbox", never repeating the client name the
        # combo box above already shows.
        assert widget.remote_identity_label.text() == "Sandbox"
        assert "/" not in widget.remote_identity_label.text()
        assert "Connected" in widget.remote_status.text_label.text()
        assert "1/1 running" in widget.remote_status.text_label.text()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_remote_identity_hidden_when_no_target(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        remote = make_remote_controller(tmp_path)
        controller = make_controller(tmp_path, remote=remote)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        widget._show_remote()
        # `isHidden()` reflects this widget's own explicit visibility flag
        # regardless of the (never-shown) top-level's own visibility -
        # `isVisible()` would be False either way here and prove nothing.
        assert widget.remote_identity_label.isHidden()
        assert "No remote environment" in widget.remote_status.text_label.text()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())
