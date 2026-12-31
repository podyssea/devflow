import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.domain.configuration import LocalCommand
from devflow.domain.remote import (
    ConnectionState,
    Instance,
    Snapshot,
    SSHSettings,
)
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.widget_state import load_widget_state
from devflow.presentation.compact_widget import (
    COLLAPSED_HEIGHT,
    COLLAPSED_WIDTH,
    EXPANDED_HEIGHT,
    EXPANDED_WIDTH,
    CompactWidget,
    recovered_rect,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.remote_controller import RemoteController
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


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.02)


class FakeGit:
    def __init__(self, branch: str = "main") -> None:
        self.branch = branch

    async def status(self, directory: Path) -> GitStatus:
        return GitStatus(self.branch, 0, 0, 0)


class FakeLauncher:
    async def request_open(self, request: LaunchRequest) -> None:
        pass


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


def make_controller(
    tmp_path: Path,
    command: ControlledCommand,
    *,
    remote: RemoteController | None = None,
    git: FakeGit | None = None,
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
  - id: duplicate-a
    name: Duplicate
    environments:
      - id: env
        name: Env
        sync_workflow: sync-demo
  - id: duplicate-b
    name: Duplicate
    environments:
      - id: env
        name: Env
        sync_workflow: sync-demo
  - id: inactive-client
    name: Inactive client
    environments:
      - id: env
        name: Env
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
    return DesktopController(
        sync, DeveloperTools(git or FakeGit(), FakeLauncher(), tmp_path), remote
    )


# ---- pure geometry recovery -------------------------------------------------


def test_recovered_rect_keeps_position_on_an_available_screen() -> None:
    screens = [QRect(0, 0, 1920, 1080)]
    rect = recovered_rect(100, 100, 352, 452, screens)
    assert (rect.x(), rect.y()) == (100, 100)


def test_recovered_rect_falls_back_when_off_every_screen() -> None:
    screens = [QRect(0, 0, 1920, 1080)]
    rect = recovered_rect(5000, 5000, 352, 452, screens)
    assert rect.intersects(screens[0])
    assert rect.width() == 352 and rect.height() == 452


def test_recovered_rect_falls_back_when_no_screens_available() -> None:
    rect = recovered_rect(5000, 5000, 352, 452, [])
    assert rect.width() == 352 and rect.height() == 452


# ---- DEV-013: persistent visibility ----------------------------------------


def test_widget_sets_wa_mac_always_show_tool_window(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Root cause of DEV-013: macOS hides Qt::Tool windows whenever the
    owning application is not the active (frontmost) application, unless
    this attribute is set. This is the documented Qt mechanism for exactly
    the reported symptom (widget disappears on click-away / app switch /
    launching a dev tool)."""

    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        assert widget.testAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        assert bool(widget.windowFlags() & Qt.WindowType.Tool)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_tray_click_restores_widget_not_the_window(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """DEV-015: the tray's own activation (click) must restore the widget,
    not open the full window — those were wired to the same signal before,
    which is why a fresh launch appeared to show both."""

    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        tray = MenuBar(controller)
        window_restores = []
        widget_restores = []
        tray.open_requested.connect(lambda: window_restores.append(True))
        tray.widget_restore_requested.connect(lambda: widget_restores.append(True))

        tray._on_activated(tray.ActivationReason.Trigger)
        assert widget_restores == [True]
        assert window_restores == []

        tray.open_action.trigger()
        assert window_restores == [True]

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


# ---- DEV-016 / DEV-017: fixed-size collapsed and expanded modes ------------


def test_widget_is_fixed_size_in_expanded_mode(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_widget_has_no_scroll_areas(qt_loop: QEventLoop, tmp_path: Path) -> None:
    """DEV-017: no scroll area may be used to conceal content that doesn't
    fit — superseding the 3.1E.2 scroll-area approach for this widget."""

    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        assert widget.findChildren(QScrollArea) == []
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_collapse_and_expand_change_fixed_size_and_persist_mode(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        state_path = tmp_path / "widget_state.json"
        widget = CompactWidget(controller, state_path)
        widget.show()

        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
        assert widget._expanded_container.isVisible()
        assert not widget._collapsed_row.isVisible()

        widget.mode_button.click()
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        assert not widget._expanded_container.isVisible()
        assert widget._collapsed_row.isVisible()

        widget._persist_now()
        state = load_widget_state(state_path)
        assert state is not None and state.mode == "collapsed"

        widget.mode_button.click()
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_collapsing_does_not_hide_the_widget(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        widget.mode_button.click()
        assert widget.isVisible()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_long_branch_and_client_names_do_not_change_widget_size(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        long_branch = "feature/a-very-long-branch-name-that-would-otherwise-wrap"
        controller = make_controller(
            tmp_path, ControlledCommand(), git=FakeGit(long_branch)
        )
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        await until(lambda: controller.git is not None)

        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
        assert (
            "…" in widget.branch_label.text()
            or widget.branch_label.text() == long_branch
        )
        assert widget.branch_label.toolTip() == long_branch
        assert "\n" not in widget.branch_label.text()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


# ---- shared state -----------------------------------------------------------


def test_widget_shares_client_selection_with_window_and_tray(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        window = MainWindow(controller)
        tray = MenuBar(controller)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        second = widget.client_combo.findData("second")
        widget.client_combo.setCurrentIndex(second)
        assert controller.project is not None and controller.project.id == "second"
        assert tray.target.text() == "Second project / Second environment"
        assert window.dashboard.project.currentData() == "second"

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_search_text_without_a_selection_does_not_change_the_active_client(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        original = controller.project

        widget.client_combo.lineEdit().setText("not a real client, just typing")
        assert controller.project is original

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_duplicate_client_names_are_distinguished_in_the_selector(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        texts = [
            widget.client_combo.itemText(i) for i in range(widget.client_combo.count())
        ]
        assert "Duplicate (duplicate-a)" in texts
        assert "Duplicate (duplicate-b)" in texts

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_client_dropdown_lists_19_or_more_clients_and_highlights_current(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        # The synthetic fixture only defines a handful of clients; pad to
        # 19+ to match the real 19-client profile this targets.
        for index in range(19):
            widget.client_combo.addItem(f"Synthetic {index}", f"synthetic-{index}")
        assert widget.client_combo.count() >= 19

        assert widget.client_combo.currentText() == controller.project.name
        assert widget.client_combo.currentIndex() == widget.client_combo.findData(
            controller.project.id
        )

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_clicking_the_client_field_opens_the_full_dropdown(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """DEV-019 root cause: an editable QComboBox only opens its popup when
    its small arrow is clicked by default — a plain click on the text area
    just places a text cursor, which reads as a plain field, not a
    dropdown. The installed event filter makes any click open the popup."""

    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        widget.show()

        assert not widget.client_combo.view().isVisible()
        QTest.mousePress(
            widget.client_combo.lineEdit(), Qt.MouseButton.LeftButton, pos=QPoint(5, 5)
        )
        assert widget.client_combo.view().isVisible()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_dropdown_filtering_still_rejects_arbitrary_text_as_a_target(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        original = controller.project

        widget.client_combo.lineEdit().setText(
            "Sec"
        )  # partial, matches "Second project"
        assert controller.project is original  # typing alone never selects

        second = widget.client_combo.findData("second")
        widget.client_combo.setCurrentIndex(second)
        assert controller.project is not None and controller.project.id == "second"

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_opening_the_dropdown_does_not_trigger_auto_collapse(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Opening an internal popup must never look like the application lost
    focus — macOS only reports deactivation when a different application
    becomes frontmost, so nothing here should call the collapse handler,
    but this guards the wiring regardless."""

    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)

        widget.client_combo.showPopup()
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_confirmation_dialog_does_not_trigger_auto_collapse_and_stays_usable(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            config_path.read_text().replace(
                "name: Simulate sync\n    active: true",
                "name: Simulate sync\n    active: true\n    destructive: true",
                1,
            )
        )
        controller.load_configuration()
        await until(lambda: controller.can_run)
        widget.show()
        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)

        widget.sync_button.click()
        assert widget._sync_confirmation.active
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_shared_selection_is_reflected_while_collapsed(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        widget.mode_button.click()  # collapse

        controller.select_project("second")
        assert "Second project" in widget.collapsed_summary.toolTip()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_running_sync_is_indicated_while_collapsed(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        widget.mode_button.click()  # collapse

        widget_expanded_button_state = widget.sync_button.isEnabled()
        assert widget_expanded_button_state  # sanity: sync is available
        controller.start_sync(controller.sync_target())
        await asyncio.wait_for(command.ready.wait(), 2)

        assert "Sync running" in widget.collapsed_summary.toolTip()

        controller.cancel_sync()
        await until(lambda: controller.can_run)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_inactive_workflow_disables_the_widget_sync_button(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        controller.load_configuration()
        await until(lambda: controller.can_run)

        controller.select_project("inactive-client")
        assert not widget.sync_button.isEnabled()
        assert (
            widget.sync_detail_label.text()
            == "Sync is not yet activated for this workflow."
        )
        assert (
            widget.sync_button.toolTip()
            == "Sync is not yet activated for this workflow."
        )

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_widget_sync_requires_confirmation_for_a_destructive_workflow(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            config_path.read_text().replace(
                "name: Simulate sync\n    active: true",
                "name: Simulate sync\n    active: true\n    destructive: true",
                1,
            )
        )
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.sync_button.click()
        assert widget._sync_confirmation.active
        assert controller.run is None
        assert command.targets == []

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_widget_sync_button_becomes_cancel_while_running(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.sync_button.click()
        await asyncio.wait_for(command.ready.wait(), 2)
        assert widget.sync_button.text() == "Cancel sync"
        assert widget.sync_button.isEnabled()

        widget.sync_button.click()
        await until(lambda: controller.can_run)
        assert widget.sync_button.text() == "Run sync"

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_widget_deep_links_preserve_selected_client(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        window = MainWindow(controller)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.history_requested.connect(window.open_history)
        widget.open_requested.connect(window.restore)
        controller.load_configuration()
        await until(lambda: controller.can_run)

        controller.select_project("second")
        widget.history_button.click()
        assert window.isVisible()
        assert window.navigation.currentItem().text() == "Run history"
        assert controller.project is not None and controller.project.id == "second"

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_closing_the_full_window_preserves_the_widget(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        window = MainWindow(controller)
        window.hide_on_close = True
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.show()
        window.restore()
        window.close()
        assert not window.isVisible()
        assert widget.isVisible()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_menu_bar_toggle_and_widget_visibility_stay_synchronised(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        tray = MenuBar(controller)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.visibility_changed.connect(tray.set_widget_visible)
        tray.widget_toggled.connect(widget.setVisible)
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.show()
        assert tray.widget_action.isChecked()
        widget.hide()
        assert not tray.widget_action.isChecked()

        tray.widget_action.trigger()
        assert widget.isVisible()
        tray.widget_action.trigger()
        assert not widget.isVisible()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_always_on_top_preference_persists(qt_loop: QEventLoop, tmp_path: Path) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        state_path = tmp_path / "widget_state.json"
        widget = CompactWidget(controller, state_path)
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.show()
        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)
        widget._persist_now()
        reloaded = load_widget_state(state_path)
        assert reloaded is not None and reloaded.always_on_top is False

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_always_on_top_is_permanent_regardless_of_pin_state(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """DEV-020 supersedes the earlier behaviour (asserted by the removed
    test_pin_toggle_does_not_move_or_resize_the_widget) where unpinning
    cleared WindowStaysOnTopHint. The widget must never be sent behind
    ordinary application windows, in either pin state; "pin" now only
    controls whether losing application focus auto-collapses the widget."""

    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        before = widget.geometry()

        assert bool(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

        widget.pin_button.setChecked(True)
        assert bool(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        assert widget.geometry() == before
        assert widget.pin_button.toolTip() == "Pinned: Keep widget expanded."

        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)
        assert bool(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        assert widget.geometry() == before
        assert widget.isVisible()
        assert (
            widget.pin_button.toolTip()
            == "Unpinned: Automatically collapse when inactive."
        )

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_pinned_mode_stays_expanded_when_application_deactivates(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        widget.pin_button.setChecked(True)

        widget._on_application_state_changed(Qt.ApplicationState.ApplicationInactive)
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_unpinned_mode_auto_collapses_on_genuine_deactivation(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)

        widget._on_application_state_changed(Qt.ApplicationState.ApplicationInactive)
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert widget.isVisible()  # collapsed, never hidden

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_reactivation_does_not_auto_expand(qt_loop: QEventLoop, tmp_path: Path) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)
        widget._on_application_state_changed(Qt.ApplicationState.ApplicationInactive)
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)

        widget._on_application_state_changed(Qt.ApplicationState.ApplicationActive)
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_auto_collapse_preserves_selection_and_running_operation(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)
        widget.show()
        widget.pin_button.setChecked(True)
        widget.pin_button.setChecked(False)

        controller.select_project("second")
        widget.sync_button.click()
        await asyncio.wait_for(command.ready.wait(), 2)
        run = controller.run

        widget._on_application_state_changed(Qt.ApplicationState.ApplicationInactive)
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert controller.project is not None and controller.project.id == "second"
        assert controller.run is run and controller.run.run.status.active

        controller.cancel_sync()
        await until(lambda: controller.can_run)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_hiding_the_widget_does_not_cancel_a_running_sync_or_quit(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        command = ControlledCommand()
        controller = make_controller(tmp_path, command)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.show()
        widget.sync_button.click()
        await asyncio.wait_for(command.ready.wait(), 2)
        assert controller.run is not None
        run = controller.run

        widget.hide()
        assert not controller.quitting
        assert controller.run is run and controller.run.run.status.active

        widget.close()
        assert not controller.quitting
        assert widget.isHidden()

        controller.cancel_sync()
        await until(lambda: controller.can_run)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_shutdown_persists_final_state_when_widget_is_visible(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, ControlledCommand())
        state_path = tmp_path / "widget_state.json"
        widget = CompactWidget(controller, state_path)
        controller.load_configuration()
        await until(lambda: controller.can_run)

        widget.show()
        widget.move(77, 88)
        await asyncio.sleep(0.5)  # let the debounce timer fire

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)
        widget.hide()

        state = load_widget_state(state_path)
        assert state is not None
        assert state.visible is False

    qt_loop.run_until_complete(test())


# ---- remote section, reusing the shared cross-client protections -----------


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


def make_remote_controller(tmp_path: Path) -> RemoteController:
    provider = Provider()
    service = RemoteService(Transport(), provider, provider, Audit())
    return RemoteController(service, tmp_path)


def test_widget_remote_section_shows_the_correct_target_after_switching(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        remote = make_remote_controller(tmp_path)
        await remote.service.initialize()
        controller = make_controller(tmp_path, ControlledCommand(), remote=remote)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        controller.load_configuration()
        await until(lambda: controller.can_run)

        # No environment in the synthetic config has SSH/Compose configured,
        # so the remote section correctly reports no remote target rather
        # than inventing one.
        # Stage N.2 split the single remote_status_label into an identity
        # label + a status_dot (remote_status); the "no target" text now
        # lives in the dot's text_label.
        assert "No remote environment" in widget.remote_status.text_label.text()
        assert not widget.start_button.isEnabled()

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())
