"""DevFlow Native macOS Redesign - Stage N.4 regression tests.

Focused coverage for the full-window shell (sidebar width/contrast,
borderless panel groups, native scrollbars) and the Dashboard redesign
(single toggling sync button, status_dot wiring for sync/git/remote,
tool-launcher icons, icon-only Git refresh) - plus a regression guard for
a real layout bug found and fixed this stage (a status_dot's parent
layout not picking up a long text change within a single event-loop
pass, which clipped the Git status line).
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.domain.remote import ConnectionState, Instance, Snapshot, SSHSettings
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation.components import set_status_dot, status_dot
from devflow.presentation.controller import DesktopController
from devflow.presentation.remote_controller import RemoteController
from devflow.presentation.theme import DARK, LIGHT, apply_theme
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
        return GitStatus("main", 2, 1, 3)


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


# ---- sidebar: width + contrast --------------------------------------------


def test_sidebar_width_is_210(qt_loop: QEventLoop, tmp_path: Path) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    sidebar = window.navigation.parentWidget()
    assert sidebar.objectName() == "sidebar"
    assert sidebar.width() == 210


def _lum_channel(c: float) -> float:
    c = c / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    r, g, b = _lum_channel(r), _lum_channel(g), _lum_channel(b)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(c1: str, c2: str) -> float:
    l1, l2 = _relative_luminance(c1), _relative_luminance(c2)
    l1, l2 = max(l1, l2), min(l1, l2)
    return (l1 + 0.05) / (l2 + 0.05)


@pytest.mark.parametrize("colors", [LIGHT, DARK])
def test_sidebar_is_meaningfully_distinct_from_background(colors) -> None:
    """Stage N.1/N.2's sidebar/background values measured at a 1.02-1.05
    contrast ratio - essentially the same color. Stage N.4 deepened
    `sidebar` specifically for "better separation between sidebar and
    content"; guards against that separation quietly regressing back to
    imperceptible."""
    assert _contrast(colors.sidebar, colors.background) >= 1.08


@pytest.mark.parametrize("colors", [LIGHT, DARK])
def test_text_and_muted_clear_contrast_against_the_new_sidebar(colors) -> None:
    assert _contrast(colors.text, colors.sidebar) >= 4.5
    assert _contrast(colors.muted, colors.sidebar) >= 4.5


# ---- panel borders: removed for full-window pages, untouched for N.2 -----
#
# The `QFrame[panel="true"]` rule this originally guarded ("border: 0, not
# the 1px border every full-window page used to draw") was removed
# entirely in Stage N.5, once the last page still using the shared
# `panel()` component (Containers/Logs/History/Settings) was redesigned
# off it - there is no longer a `panel()` property-based rule to check at
# all. `test_stage_n5_visual.py::test_no_page_anywhere_uses_the_retired_panel_component`
# supersedes this with a stronger guarantee (the component itself no
# longer exists, not just that its border is 0).


def test_compact_widget_surface_still_has_its_own_border(qt_loop: QEventLoop) -> None:
    """Stage N.4 explicitly must not change the accepted N.2 compact
    widget - a regression here would mean the shared panel-border removal
    leaked into `#widgetSurface` too."""
    app = QApplication.instance()
    apply_theme(app)
    sheet = app.styleSheet()
    rule_start = sheet.index("QWidget#widgetSurface")
    rule = sheet[rule_start : rule_start + 200]
    assert "border: 1px solid" in rule


def test_native_scrollbar_styling_present(qt_loop: QEventLoop) -> None:
    app = QApplication.instance()
    apply_theme(app)
    assert "QScrollBar:vertical" in app.styleSheet()
    assert "QScrollBar::handle:vertical" in app.styleSheet()


# ---- status_dot clipping regression (the real bug found this stage) ------


def test_set_status_dot_resizes_within_a_single_event_loop_pass(
    qt_loop: QEventLoop,
) -> None:
    """Found via the Dashboard's Git status line: replacing a short/empty
    status_dot text with a long one left the widget's on-screen geometry
    stuck at the old (narrow) width even though sizeHint() had already
    grown - visibly clipping the text mid-word. `set_status_dot` now
    calls `updateGeometry()` to force the parent layout to pick up the
    change immediately rather than relying on an incidental extra
    event-loop pass."""
    app = QApplication.instance()
    container = QWidget()
    container.resize(800, 100)
    layout = QVBoxLayout(container)
    widget = status_dot("")
    layout.addWidget(widget)
    container.show()
    app.processEvents()

    long_text = "Dirty · 2 modified · 1 staged · 3 untracked"
    set_status_dot(widget, long_text, "warning")
    app.processEvents()  # exactly one pass - the bug needed a second to settle

    assert widget.width() >= widget.sizeHint().width()
    assert widget.text_label.text() == long_text


# ---- Dashboard: single toggling sync button -------------------------------


def test_dashboard_shows_exactly_one_of_run_or_cancel(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    dashboard = window.dashboard

    dashboard.show_controls(controller)
    # `isHidden()` reflects each widget's own explicit visibility flag
    # regardless of the (never-shown) top-level window's own visibility -
    # `isVisible()` would read False for both here regardless, proving
    # nothing.
    assert dashboard.run_button.isHidden() != dashboard.cancel_button.isHidden()


def test_dashboard_sync_status_and_git_summary_are_status_dots(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    dashboard = window.dashboard
    for widget in (dashboard.status, dashboard.git_summary, dashboard.remote_info):
        assert hasattr(widget, "dot")
        assert hasattr(widget, "text_label")


def test_dashboard_tool_launcher_buttons_have_icons(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Stage N.4 correction: launcher buttons moved off QPushButton's own
    icon()+text() slot (whose icon-to-label gap can't be adjusted via
    QSS - confirmed directly) onto a custom `_LaunchButton` with its own
    `icon_label`/`text_label` children instead, so `.icon()` itself is
    no longer how these buttons carry their icon."""
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    for button in window.dashboard.launch_buttons.values():
        assert not button.icon_label.pixmap().isNull()


def test_dashboard_git_refresh_is_an_icon_toolbar_control(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    refresh = window.dashboard.git_refresh
    assert refresh.objectName() == "toolbarControl"
    assert not refresh.icon().isNull()


def test_show_launch_disables_unavailable_buttons_with_a_reason(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """`show_launch` must never leave a button both disabled-by-the-
    controller and visually indistinguishable from enabled - every
    unavailable kind gets `setEnabled(False)` plus a non-empty tooltip
    explaining why (checked generically across whatever the controller
    actually reports unavailable, rather than assuming one specific kind
    - the synthetic example config configures all four launchers)."""
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    window.dashboard.show_launch(controller)
    for kind, button in window.dashboard.launch_buttons.items():
        available = controller.launch_available(kind)
        assert button.isEnabled() == available
        if not available:
            assert button.toolTip()


# ---- remote info: identity/status split, no misleading "unavailable" -----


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


def test_remote_without_compose_reads_connected_not_unavailable(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """No Compose project configured for this environment means there is
    nothing to report container status on - must never be shown as
    "Status unavailable" (which would imply a failed fetch, not an
    intentional absence of configuration)."""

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
        window = MainWindow(controller)
        controller.load_configuration()
        await until(lambda: controller.can_run)
        controller.select_project("studio")
        remote.select(controller.config, controller.project, controller.environment)
        await remote.service.transport.connect(remote.target.ssh)
        window.dashboard.show_remote(remote)

        assert window.dashboard.remote_info.text_label.text() == "Connected"
        assert "Status unavailable" not in window.dashboard.remote_detail.text()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


# ---- Stage N.4 structural correction: no card backgrounds, real sections -


def test_dashboard_has_no_elevated_card_panels(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """The first N.4 pass only removed panel() borders, leaving the
    elevated card *backgrounds* in place - explicitly rejected as "still
    resembles the previous card-heavy interface". The corrected Dashboard
    must not use the shared `panel()` component (QFrame with the
    `panel` dynamic property) at all anymore."""
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    panels = [
        child
        for child in window.dashboard.findChildren(QWidget)
        if child.property("panel") is True
    ]
    assert panels == []


@pytest.mark.parametrize("colors", [LIGHT, DARK])
def test_console_is_visually_distinct_from_the_page_background(colors) -> None:
    """Found this stage: `DARK.console` was identical to `DARK.background`
    - invisible as a distinct surface once the console lost its
    panel() card border (removing that border is exactly what this
    correction asked for). LIGHT never had this problem; guarding both
    themes against it recurring."""
    assert colors.console != colors.background


def test_sync_status_shares_a_row_with_the_run_cancel_button(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """ "Keep sync status visually associated with the Run/Cancel
    action" - the status_dot must live in the same layout as the action
    buttons (a single row), not a separate line below it."""
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    dashboard = window.dashboard
    run_layout = dashboard.run_button.parentWidget().layout()
    status_layout = dashboard.status.parentWidget().layout()
    assert run_layout is status_layout


def test_dashboard_console_grows_when_window_is_enlarged(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """ "Give the live output console more available vertical space.
    Allow it to grow when the window is enlarged." - verified by actually
    resizing the window and comparing the console's real height, not
    just inspecting layout stretch factors."""
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    window.show()
    window.resize(1100, 760)
    QApplication.instance().processEvents()
    normal_height = window.dashboard.output.height()

    window.resize(1100, 1200)
    for _ in range(5):
        QApplication.instance().processEvents()
    enlarged_height = window.dashboard.output.height()

    assert enlarged_height > normal_height + 200


def test_sidebar_brand_shows_the_devflow_mark(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    assert not window.brand_icon.pixmap().isNull()
