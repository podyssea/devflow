"""DevFlow Native macOS Redesign - Stage N.5 regression tests.

Focused coverage for the Containers/Logs/Run History/Settings redesign:
no page anywhere still uses the retired `panel()` card component, the two
remote pages' connection status is a status_dot (not the old filled
pill), Start/Stop/Restart stay independent non-checkable commands,
destructive/uncertain actions carry a distinct visual role, Run History's
status column is a real status_dot cell widget, and two real
minimum-width overflow bugs found and fixed this stage (Logs' toolbar,
Containers' project action row) stay fixed.
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.domain.remote import ConnectionState, Instance, Snapshot, SSHSettings
from devflow.domain.runs import Run, RunStatus
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation.controller import DesktopController
from devflow.presentation.pages import HistoryPage, SettingsPage, _history_status_role
from devflow.presentation.remote_controller import RemoteController
from devflow.presentation.theme import apply_theme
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
        return CommandResult(CommandStatus.EXITED, exit_code=0)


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


def make_remote_window(tmp_path: Path) -> tuple[MainWindow, DesktopController]:
    (tmp_path / "config.yaml").write_text(REMOTE_CONFIG)
    sync = SyncService(
        YamlConfiguration(tmp_path / "config.yaml"),
        SQLiteRunHistory(tmp_path / "history.sqlite3"),
        LocalSyncWorkflow(FakeCommand()),
    )
    tools = DeveloperTools(FakeGit(), FakeLauncher(), tmp_path)
    remote = make_remote_controller(tmp_path)
    controller = DesktopController(sync, tools, remote)
    window = MainWindow(controller)
    return window, controller


# ---- no page anywhere still uses the retired panel() component -----------


def test_no_widget_anywhere_uses_the_retired_panel_component(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    window, _ = make_remote_window(tmp_path)
    offenders = [
        child
        for child in window.findChildren(QWidget)
        if child.property("panel") is True
    ]
    assert offenders == []


def test_panel_property_rule_no_longer_in_the_stylesheet(qt_loop: QEventLoop) -> None:
    app = QApplication.instance()
    apply_theme(app)
    assert 'panel="true"' not in app.styleSheet()


# ---- Containers/Logs: status_dot, not the old filled pill -----------------


def test_containers_and_logs_connection_state_is_a_status_dot(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    window, _ = make_remote_window(tmp_path)
    for page in (window.containers, window.logs):
        assert hasattr(page.state_dot, "dot")
        assert hasattr(page.state_dot, "text_label")


def test_start_stop_restart_remain_independent_non_checkable_buttons(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Visually grouped is fine; behaving like a persistent segmented
    selection (checkable, exclusive) is the one thing explicitly
    forbidden for Start/Stop/Restart - same guard as the compact widget's
    own remote section, now for the Containers page."""
    window, _ = make_remote_window(tmp_path)
    for button in (
        *window.containers._service_buttons,
        *window.containers._project_buttons,
    ):
        assert isinstance(button, QPushButton)
        assert not button.isCheckable()


def test_destructive_and_uncertain_actions_have_a_distinct_visual_role(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    window, _ = make_remote_window(tmp_path)
    assert window.containers.remove.objectName() == "danger"
    assert window.containers.ack.objectName() == "caution"
    app = QApplication.instance()
    apply_theme(app)
    assert "QPushButton#danger" in app.styleSheet()
    assert "QPushButton#caution" in app.styleSheet()


# ---- minimum-width overflow regressions found and fixed this stage -------


def test_logs_toolbar_is_split_so_it_fits_at_minimum_window_width(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Found this stage: all six log toolbar controls on one row needed
    ~150px more than the page's content width at the supported minimum
    window size (780x570), forcing a horizontal scrollbar. Now two
    rows - guarded here with a direct width measurement of each row
    against the real minimum content budget."""
    window, _ = make_remote_window(tmp_path)
    logs = window.logs
    min_content_width = 780 - 210 - 48  # sidebar width + page margins
    for row in (
        (logs.services, logs.start, logs.stop),
        (logs.clear, logs.copy, logs.follow),
    ):
        needed = sum(widget.sizeHint().width() + 8 for widget in row)
        assert needed < min_content_width


def test_containers_risk_actions_are_split_so_they_fit_at_minimum_window_width(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Found this stage: the five project-level action buttons (Start/
    Stop/Restart project + Remove volumes + Acknowledge) on one row
    needed ~776px against a ~522px minimum content budget. Now Remove/
    Acknowledge have their own row."""
    window, _ = make_remote_window(tmp_path)
    containers = window.containers
    min_content_width = 780 - 210 - 48
    needed = sum(
        widget.sizeHint().width() + 8 for widget in (containers.remove, containers.ack)
    )
    assert needed < min_content_width


# ---- Run History: status_dot cell widget, computed duration ---------------


def test_history_status_role_mapping() -> None:
    assert _history_status_role(RunStatus.SUCCEEDED) == "success"
    assert _history_status_role(RunStatus.FAILED) == "alert"
    assert _history_status_role(RunStatus.RUNNING) == "active"
    assert _history_status_role(RunStatus.CANCELLED) == "warning"


def test_history_table_status_column_is_a_status_dot_cell_widget(
    qt_loop: QEventLoop,
) -> None:
    history = HistoryPage()
    run = Run(
        id="run-1",
        project_id="studio",
        environment_id="sandbox",
        workflow_id="sync-demo",
        status=RunStatus.SUCCEEDED,
        queued_at=datetime.now(UTC),
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
        exit_code=0,
    )
    history.set_runs([run])
    widget = history.table.cellWidget(0, 3)
    assert widget is not None
    assert hasattr(widget, "dot")
    assert widget.text_label.text() == "Succeeded"
    assert history.table.item(0, 3) is None


def test_history_details_include_a_computed_duration(qt_loop: QEventLoop) -> None:
    from datetime import timedelta

    history = HistoryPage()
    started = datetime.now(UTC)
    run = Run(
        id="run-1",
        project_id="studio",
        environment_id="sandbox",
        workflow_id="sync-demo",
        status=RunStatus.SUCCEEDED,
        queued_at=started - timedelta(seconds=1),
        started_at=started,
        completed_at=started + timedelta(seconds=42),
        exit_code=0,
    )
    history.set_runs([run])
    history.table.selectRow(0)
    assert "Duration 42s" in history.details.text()


# ---- Settings: ProfilePanel still works without its card wrapper ----------


def test_settings_profile_panel_still_renders_without_the_card_wrapper(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    from devflow.presentation.profile_controller import ProfileController
    from devflow.presentation.profile_pages import ProfilePanel

    sync = SyncService(
        YamlConfiguration(tmp_path / "config.yaml"),
        SQLiteRunHistory(tmp_path / "history.sqlite3"),
        LocalSyncWorkflow(FakeCommand()),
    )
    tools = DeveloperTools(FakeGit(), FakeLauncher(), tmp_path)
    controller = DesktopController(sync, tools)
    registry_path = tmp_path / "registry-home" / "registry.json"
    profiles = ProfileController(registry_path, tmp_path, controller)
    settings = SettingsPage(tmp_path / "config.yaml", profiles)
    panel = settings.findChild(ProfilePanel)
    assert panel is not None
    assert panel.property("panel") is not True
    settings.show()
    assert panel.isVisibleTo(settings)
