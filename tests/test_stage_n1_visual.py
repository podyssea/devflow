"""DevFlow Native macOS Redesign - Stage N.1 regression tests.

Focused coverage for the shared design-foundation additions: refined
light/dark tokens (contrast already covered by test_graphite_visual.py's
parametrized checks, which run against these same values), the reusable
`status_dot` component, the five sidebar navigation icons, and the
`toolbarControl` QSS class - none of this is wired into a specific page
yet, so these tests exercise the components directly rather than through
Dashboard/Containers/Logs.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QToolButton
from qasync import QEventLoop

import devflow.presentation.theme as theme_module
from devflow.application.developer_tools import DeveloperTools
from devflow.application.sync import SyncService
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation import icons
from devflow.presentation.components import set_status_dot, status_dot
from devflow.presentation.controller import DesktopController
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


def make_controller(tmp_path: Path) -> DesktopController:
    config = tmp_path / "config.yaml"
    config.write_text(EXAMPLE.read_text())
    sync = SyncService(
        YamlConfiguration(config),
        SQLiteRunHistory(tmp_path / "history.sqlite3"),
        LocalSyncWorkflow(FakeCommand()),
    )
    tools = DeveloperTools(FakeGit(), FakeLauncher(), tmp_path)
    return DesktopController(sync, tools)


# ---- status_dot --------------------------------------------------------


def test_status_dot_carries_text_separately_from_the_dot(qt_loop: QEventLoop) -> None:
    widget = status_dot("Connected", role="success")
    assert widget.text_label.text() == "Connected"
    assert widget.dot.property("role") == "success"
    assert widget.dot.text() == "●"


def test_set_status_dot_updates_text_and_role(qt_loop: QEventLoop) -> None:
    widget = status_dot("Disconnected", role="alert")
    set_status_dot(widget, "Connected", role="success")
    assert widget.text_label.text() == "Connected"
    assert widget.dot.property("role") == "success"


def test_status_dot_text_is_never_role_only(qt_loop: QEventLoop) -> None:
    """The dot's color is an accelerator, not the sole carrier of state -
    an empty role must still leave a readable text description."""
    widget = status_dot("Idle", role="")
    assert widget.text_label.text() == "Idle"


# ---- sidebar navigation icons -------------------------------------------


@pytest.mark.parametrize(
    "factory",
    [
        icons.dashboard_icon,
        icons.containers_icon,
        icons.logs_icon,
        icons.history_icon,
        icons.settings_icon,
    ],
)
def test_sidebar_icon_factories_produce_non_null_icons(
    qt_loop: QEventLoop, factory
) -> None:
    icon = factory("#1D1D1F")
    assert isinstance(icon, QIcon)
    assert not icon.isNull()


def test_main_window_navigation_items_have_icons(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    assert window.navigation.count() == 3
    for row in range(window.navigation.count()):
        assert not window.navigation.item(row).icon().isNull()


def test_navigation_icons_refresh_on_theme_change(
    qt_loop: QEventLoop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = make_controller(tmp_path)
    window = MainWindow(controller)
    before = window.navigation.item(0).icon().pixmap(16, 16).toImage()
    # window.py did `from theme import current_colors`, binding its own
    # name - patching theme_module's attribute wouldn't reach it.
    monkeypatch.setattr(
        "devflow.presentation.window.current_colors",
        lambda app, c=theme_module.DARK: c,
    )
    window._refresh_navigation_icons()
    after = window.navigation.item(0).icon().pixmap(16, 16).toImage()
    assert before != after


# ---- toolbarControl ------------------------------------------------------


@pytest.mark.parametrize("colors", [theme_module.LIGHT, theme_module.DARK])
def test_toolbar_control_class_is_present_in_the_stylesheet(
    qt_loop: QEventLoop, colors, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance()
    monkeypatch.setattr(theme_module, "current_colors", lambda app, c=colors: c)
    apply_theme(app)
    assert "QToolButton#toolbarControl" in app.styleSheet()


def test_toolbar_control_button_constructs_and_is_checkable(
    qt_loop: QEventLoop,
) -> None:
    """Borderless toolbar-style controls are reusable via object name alone
    - no bespoke subclass required - and may be used as checked/pressed
    toggles (e.g. a view-mode switch) without extra styling."""
    button = QToolButton()
    button.setObjectName("toolbarControl")
    button.setCheckable(True)
    button.setChecked(True)
    assert button.objectName() == "toolbarControl"
    assert button.isChecked()
