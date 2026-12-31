"""DevFlow Graphite Design 2.0 - Prototype 1 final refinements: rounded
transparent window, animated expand/collapse, collapsed docking, and
expanded-position restoration/persistence.

Most tests run under the offscreen platform, where `_should_animate()`
is False by design (no real compositor, and it must not break the
existing synchronous assertions elsewhere in the suite) - toggles apply
instantly there, which is exactly what most of these tests want to
verify (final geometry, docking math, position bookkeeping). A handful
of tests explicitly monkeypatch `_should_animate` to True to exercise the
actual QPropertyAnimation machinery (interruption, reversal, mid-flight
state) - Qt's animation timers run independently of the platform plugin,
confirmed directly before writing these.
"""

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

import devflow.presentation.compact_widget as compact_widget_module
from devflow.application.developer_tools import DeveloperTools
from devflow.application.sync import SyncService
from devflow.domain.configuration import LocalCommand
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.widget_state import (
    WidgetState,
    load_widget_state,
    save_widget_state,
)
from devflow.presentation.compact_widget import (
    ANIMATION_DURATION_MS,
    COLLAPSED_HEIGHT,
    COLLAPSED_WIDTH,
    EXPANDED_HEIGHT,
    EXPANDED_WIDTH,
    CompactWidget,
    collapsed_dock_position,
    default_state,
)
from devflow.presentation.controller import DesktopController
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


async def pump(seconds: float) -> None:
    app = QApplication.instance()
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        app.processEvents()
        await asyncio.sleep(0.01)


# ---- collapsed docking position (pure function) ----------------------------


def test_collapsed_dock_position_centers_horizontally_8px_below_top() -> None:
    available = QRect(0, 25, 1920, 1055)  # menu bar already excluded
    point = collapsed_dock_position(available, COLLAPSED_WIDTH)
    assert point.y() == available.top() + 8
    assert point.x() == available.center().x() - COLLAPSED_WIDTH // 2


@pytest.mark.parametrize(
    "available",
    [
        QRect(0, 25, 1920, 1055),
        QRect(0, 44, 2560, 1396),  # a monitor with a taller menu bar (notch)
        QRect(1920, 25, 1680, 1025),  # a secondary monitor offset to the right
        QRect(0, 0, 1280, 800),  # a small/low-resolution display
    ],
)
def test_collapsed_dock_position_uses_available_geometry_not_assumptions(
    available: QRect,
) -> None:
    """Must never assume menu bar height, resolution, or scale - only the
    screen's own reported available geometry."""
    point = collapsed_dock_position(available, COLLAPSED_WIDTH)
    assert point.y() == available.top() + 8
    assert available.left() <= point.x() <= available.right() - COLLAPSED_WIDTH


# ---- rounded transparent outer window (also see test_graphite_visual.py) --


def test_window_has_translucent_background_attribute(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    assert widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    # The surface (not the top-level window) owns the styled rounded
    # background - painting a QSS background on the SAME widget as
    # WA_TranslucentBackground renders nothing at all (verified directly).
    assert not widget.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    assert widget._surface.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)


# ---- instant (offscreen) geometry and mode bookkeeping ----------------------


def test_toggle_mode_reaches_exact_final_geometry_offscreen(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
    widget._toggle_mode()
    assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
    assert widget.minimumSize() == widget.maximumSize() == widget.size()
    widget._toggle_mode()
    assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
    assert widget.minimumSize() == widget.maximumSize() == widget.size()


def test_collapse_docks_at_computed_screen_position_offscreen(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.show()
    widget._toggle_mode()
    available = widget._current_screen().availableGeometry()
    expected = collapsed_dock_position(available, COLLAPSED_WIDTH)
    assert widget.pos().toTuple() == (expected.x(), expected.y())


def test_dragging_while_expanded_updates_remembered_position(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.show()
    widget.move(QPoint(321, 123))
    assert widget._expanded_position.toTuple() == (321, 123)


def test_collapsing_never_overwrites_remembered_expanded_position(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.move(QPoint(55, 66))
    widget._toggle_mode()  # collapse
    assert widget._expanded_position.toTuple() == (55, 66)
    # Dragging while collapsed must not leak into the expanded position.
    widget.move(QPoint(999, 999))
    assert widget._expanded_position.toTuple() == (55, 66)


def test_expanding_restores_the_remembered_position(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.move(QPoint(77, 88))
    widget._toggle_mode()  # collapse
    widget._toggle_mode()  # expand
    assert widget.pos().toTuple() == (77, 88)


def test_expanding_recovers_onto_a_connected_screen_if_remembered_position_is_gone(
    qt_loop: QEventLoop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Existing screen-recovery philosophy (`recovered_rect`) applies to
    the remembered expanded position too, not just the startup position -
    a monitor that held the remembered position can disappear between a
    collapse and the next expand."""
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget._expanded_position = QPoint(50_000, 50_000)  # off every screen

    class FakeScreen:
        def availableGeometry(self) -> QRect:
            return QRect(0, 0, 1920, 1080)

    monkeypatch.setattr(
        "devflow.presentation.compact_widget.QGuiApplication.screens",
        staticmethod(lambda: [FakeScreen()]),
    )
    position = widget._resolve_expanded_position()
    rect = QRect(position, widget.size())
    assert rect.intersects(QRect(0, 0, 1920, 1080))


# ---- persistence (widget_state.py + round trip) -----------------------------


def test_widget_state_round_trips_expanded_position(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    state = WidgetState(
        x=10,
        y=20,
        always_on_top=True,
        visible=True,
        mode="collapsed",
        expanded_x=111,
        expanded_y=222,
    )
    save_widget_state(path, state)
    loaded = load_widget_state(path)
    assert loaded is not None
    assert (loaded.expanded_x, loaded.expanded_y) == (111, 222)


def test_old_widget_state_file_without_expanded_position_still_loads(
    tmp_path: Path,
) -> None:
    import json

    path = tmp_path / "widget_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "x": 5,
                "y": 6,
                "always_on_top": True,
                "visible": True,
                "mode": "expanded",
            }
        )
    )
    loaded = load_widget_state(path)
    assert loaded is not None
    assert loaded.expanded_x is None
    assert loaded.expanded_y is None


def test_apply_state_migrates_missing_expanded_position_from_x_y_when_expanded(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    old_state = WidgetState(x=42, y=43, mode="expanded")  # no expanded_x/y
    widget.apply_state(old_state)
    assert widget._expanded_position.toTuple() == (42, 43)


def test_current_state_persists_expanded_position_independent_of_current_mode(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.move(QPoint(301, 302))
    widget._toggle_mode()  # now collapsed, at the dock position
    state = widget.current_state()
    assert state.mode == "collapsed"
    assert (state.x, state.y) != (301, 302)  # current position is the dock spot
    assert (state.expanded_x, state.expanded_y) == (301, 302)


def test_full_persistence_cycle_across_simulated_relaunch(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    state_path = tmp_path / "widget_state.json"
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, state_path)
    widget.apply_state(default_state())
    widget.move(QPoint(400, 410))
    widget._toggle_mode()  # collapsed, dock position
    widget.flush_state()

    reloaded = load_widget_state(state_path)
    assert reloaded is not None
    assert reloaded.mode == "collapsed"
    assert (reloaded.expanded_x, reloaded.expanded_y) == (400, 410)

    # Simulate relaunch: a fresh widget restores from that file.
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    controller2 = make_controller(second_dir)
    widget2 = CompactWidget(controller2, state_path)
    widget2.apply_state(reloaded)
    assert widget2._mode == "collapsed"
    assert widget2._expanded_position.toTuple() == (400, 410)
    widget2._toggle_mode()  # expand - should go to the restored position
    assert widget2.pos().toTuple() == (400, 410)


# ---- animation machinery (forced on, even under offscreen) ------------------


@pytest.fixture
def force_animation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "devflow.presentation.compact_widget._should_animate", lambda: True
    )


def test_animation_passes_through_a_genuine_intermediate_size(
    qt_loop: QEventLoop, tmp_path: Path, force_animation: None
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.show()

    async def run() -> None:
        widget._toggle_mode()
        assert widget._animating is True
        await asyncio.sleep(ANIMATION_DURATION_MS / 1000 / 2)
        mid_height = widget.size().height()
        assert COLLAPSED_HEIGHT < mid_height < EXPANDED_HEIGHT
        await pump(ANIMATION_DURATION_MS / 1000 + 0.3)
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert widget._animating is False
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 5)

    qt_loop.run_until_complete(run())


def test_reversing_before_completion_lands_cleanly_at_the_original_state(
    qt_loop: QEventLoop, tmp_path: Path, force_animation: None
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.show()
    start_pos = widget.pos().toTuple()

    async def run() -> None:
        widget._toggle_mode()  # start collapsing
        await asyncio.sleep(ANIMATION_DURATION_MS / 1000 / 3)
        widget._toggle_mode()  # reverse to expanding before it finished
        await pump(ANIMATION_DURATION_MS / 1000 + 0.3)
        assert widget._mode == "expanded"
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
        assert widget.pos().toTuple() == start_pos
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 5)

    qt_loop.run_until_complete(run())


def test_rapid_repeated_toggles_do_not_overlap_or_corrupt_final_state(
    qt_loop: QEventLoop, tmp_path: Path, force_animation: None
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.show()

    async def run() -> None:
        for _ in range(5):
            widget._toggle_mode()
            await asyncio.sleep(0.02)
        await pump(ANIMATION_DURATION_MS / 1000 + 0.3)
        # 5 toggles from expanded: ends collapsed.
        assert widget._mode == "collapsed"
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        assert widget._mode_animation is None
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 5)

    qt_loop.run_until_complete(run())


def test_automatic_collapse_interrupts_an_in_flight_expand_animation(
    qt_loop: QEventLoop, tmp_path: Path, force_animation: None
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.pin_button.setChecked(False)
    widget.show()

    async def run() -> None:
        widget._toggle_mode()  # collapse
        await pump(ANIMATION_DURATION_MS / 1000 + 0.2)
        widget._toggle_mode()  # start expanding
        await asyncio.sleep(0.03)
        widget._on_application_state_changed(Qt.ApplicationState.ApplicationInactive)
        await pump(ANIMATION_DURATION_MS / 1000 + 0.3)
        assert widget._mode == "collapsed"
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 5)

    qt_loop.run_until_complete(run())


def test_hide_during_animation_forces_immediate_final_state(
    qt_loop: QEventLoop, tmp_path: Path, force_animation: None
) -> None:
    """Application shutdown mid-transition must not leave an animation
    running against a widget that may be destroyed."""
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    widget.apply_state(default_state())
    widget.show()

    async def run() -> None:
        widget._toggle_mode()
        await asyncio.sleep(0.03)
        assert widget._animating is True
        widget.hide()
        assert widget._animating is False
        assert widget._mode_animation is None
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        assert widget.minimumSize() == widget.maximumSize() == widget.size()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 5)

    qt_loop.run_until_complete(run())


# ---- Reduce Motion best-effort detection -------------------------------------


def test_reduce_motion_check_fails_open_when_defaults_command_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("defaults not found")

    monkeypatch.setattr("subprocess.run", boom)
    assert compact_widget_module._reduce_motion_enabled() is False


def test_should_animate_false_under_offscreen_platform(qt_loop: QEventLoop) -> None:
    assert compact_widget_module._should_animate() is False
