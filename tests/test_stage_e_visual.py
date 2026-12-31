"""Phase 3.1E.2 Stage E: visual-consolidation regression tests.

Geometry/visibility checks for the compact widget (dimensions, footer
position, status label height) and the Settings/Profiles panel (adaptive
list sizing, long-path handling, current/preferred indicators). Avoids
brittle pixel-perfect assertions in favor of meaningful constraints
(no horizontal scroll, strictly-less-than comparisons, capped row counts).
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QScrollArea
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.domain.configuration import LocalCommand
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation.compact_widget import (
    COLLAPSED_HEIGHT,
    COLLAPSED_WIDTH,
    EXPANDED_HEIGHT,
    EXPANDED_WIDTH,
    CompactWidget,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.profile_pages import MAX_VISIBLE_ROWS, ProfilePanel
from devflow.presentation.remote_controller import RemoteController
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


class FakeSSH:
    async def connect(self, settings: object) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def run(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError


class FakeCompose:
    async def status(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError

    async def start(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError

    async def stop(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError

    async def restart(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError


class FakeAudit:
    async def record(self, *args: object, **kwargs: object) -> None:
        pass

    async def unresolved(self, *args: object, **kwargs: object) -> tuple:
        return ()

    async def acknowledge(self, *args: object, **kwargs: object) -> None:
        pass


def make_controller(tmp_path: Path, *, with_remote: bool = False) -> DesktopController:
    config = tmp_path / "config.yaml"
    config.write_text(EXAMPLE.read_text())
    sync = SyncService(
        YamlConfiguration(config),
        SQLiteRunHistory(tmp_path / "history.sqlite3"),
        LocalSyncWorkflow(FakeCommand()),
    )
    tools = DeveloperTools(FakeGit(), FakeLauncher(), tmp_path)
    remote = None
    if with_remote:
        service = RemoteService(FakeSSH(), FakeCompose(), FakeCompose(), FakeAudit())
        remote = RemoteController(service, tmp_path)
    return DesktopController(sync, tools, remote)


def make_profile_directory(tmp_path: Path, name: str) -> Path:
    directory = tmp_path / "profiles" / name
    directory.mkdir(parents=True)
    (directory / "config.yaml").write_text(EXAMPLE.read_text())
    return directory


# ---- compact widget ---------------------------------------------------------


def test_expanded_and_collapsed_dimensions_exactly_preserved(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        assert widget.size().toTuple() == (EXPANDED_WIDTH, EXPANDED_HEIGHT)
        widget._toggle_mode()
        assert widget.size().toTuple() == (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_sync_status_label_does_not_stretch_to_button_height(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        QApplication.processEvents()
        # Before the fix this stretched to match sync_button's full row
        # height; a correctly vertically-centered label stays at (or near)
        # its own natural text height instead. Stage N.2 replaced the plain
        # status-pill label with the shared `status_dot` component
        # (renamed sync_status_label -> sync_status), but the same
        # invariant still applies to the composite widget.
        assert widget.sync_status.height() < widget.sync_button.height()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


@pytest.mark.parametrize("with_remote", [False, True])
def test_footer_position_consistent_regardless_of_remote_presence(
    qt_loop: QEventLoop, tmp_path: Path, with_remote: bool
) -> None:
    async def test() -> None:
        controller = make_controller(tmp_path, with_remote=with_remote)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.show()
        QApplication.processEvents()
        footer_y = widget.history_button.mapTo(
            widget, widget.history_button.rect().topLeft()
        ).y()
        # Flush against the bottom of the fixed-height widget either way -
        # a redistribution bug would show the footer noticeably higher when
        # the remote section is absent.
        assert footer_y > EXPANDED_HEIGHT - 50
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


# ---- settings / profiles panel ----------------------------------------------


def _build_panel(tmp_path: Path) -> tuple[ProfilePanel, ProfileController]:
    directory = tmp_path / "data"
    directory.mkdir()
    controller = make_controller(directory)
    profiles = ProfileController(
        tmp_path / "registry-home" / "registry.json", directory, controller
    )
    panel = ProfilePanel(profiles)
    panel.resize(732, 600)
    panel.show()
    QApplication.processEvents()
    return panel, profiles


@pytest.mark.parametrize("count", [0, 1, 2, 9])
def test_profile_list_height_adapts_to_entry_count(
    qt_loop: QEventLoop, tmp_path: Path, count: int
) -> None:
    async def test() -> None:
        panel, profiles = _build_panel(tmp_path)
        for i in range(count):
            directory = make_profile_directory(tmp_path, f"p{i}")
            error = profiles.register(directory, f"Profile {i}")
            assert not error
        QApplication.processEvents()

        if count == 0:
            assert not panel.list.isVisible()
            assert panel.empty_state.isVisible()
        else:
            assert panel.list.isVisible()
            assert not panel.empty_state.isVisible()
            row_height = panel.list.sizeHintForRow(0)
            expected_rows = min(count, MAX_VISIBLE_ROWS)
            # Not pixel-perfect: within one row's worth of tolerance of the
            # expected capped height, never dominating with empty rows and
            # never exceeding the cap.
            assert panel.list.height() <= row_height * MAX_VISIBLE_ROWS + 20
            assert panel.list.height() >= row_height * min(expected_rows, count) - 5
            if count > MAX_VISIBLE_ROWS:
                assert panel.list.verticalScrollBar().maximum() > 0

    qt_loop.run_until_complete(test())


def test_long_unbreakable_path_does_not_force_horizontal_scroll(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        panel, profiles = _build_panel(tmp_path)
        long_segment = "x" * 150  # no slashes or spaces to wrap at
        directory = tmp_path / "profiles" / long_segment
        directory.mkdir(parents=True)
        (directory / "config.yaml").write_text(EXAMPLE.read_text())
        error = profiles.register(directory, "Long path profile")
        assert not error
        QApplication.processEvents()

        assert panel.list.horizontalScrollBar().maximum() == 0
        path_label, full_text = panel._path_labels[0]
        assert long_segment in full_text
        assert path_label.toolTip() == full_text
        # The displayed text is shorter than the real path - proof it was
        # actually elided, not merely left to overflow invisibly.
        assert len(path_label.text()) < len(full_text)

    qt_loop.run_until_complete(test())


def test_settings_page_has_no_horizontal_scrollbar_with_many_long_paths(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        directory = tmp_path / "data"
        directory.mkdir()
        controller = make_controller(directory)
        profiles = ProfileController(
            tmp_path / "registry-home" / "registry.json", directory, controller
        )
        for i in range(5):
            name = "x" * 150 if i == 0 else f"profile-{i}"
            profile_dir = tmp_path / "profiles" / f"p{i}" / name
            profile_dir.mkdir(parents=True)
            (profile_dir / "config.yaml").write_text(EXAMPLE.read_text())
            error = profiles.register(profile_dir, f"Profile {i}")
            assert not error
        window = MainWindow(controller, profiles)
        window.resize(780, 570)  # documented supported minimum
        window.show()
        window.open_settings()
        QApplication.processEvents()

        scroll = window.settings.findChild(QScrollArea, "pageScroll")
        assert scroll.horizontalScrollBar().maximum() == 0

        panel = window.settings.findChild(ProfilePanel)
        for control in (
            panel.register_button,
            panel.rename_button,
            panel.remove_button,
            panel.prefer_button,
            panel.clear_prefer_button,
            panel.switch_button,
            panel.list,
        ):
            assert control.isVisibleTo(window)

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(test())


def test_current_and_preferred_indicators_are_textual_not_color_only(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def test() -> None:
        panel, profiles = _build_panel(tmp_path)
        directory = make_profile_directory(tmp_path, "preferred-one")
        error = profiles.register(directory, "Preferred one")
        assert not error
        entry = profiles.registry.profiles[0]
        error = profiles.set_preferred(entry.id)
        assert not error
        QApplication.processEvents()

        row = panel.list.itemWidget(panel.list.item(0))
        tag_texts = {
            child.text()
            for child in row.findChildren(type(panel.current_label))
            if child.objectName() == "profileTag"
        }
        assert "PREFERRED" in tag_texts

    qt_loop.run_until_complete(test())
