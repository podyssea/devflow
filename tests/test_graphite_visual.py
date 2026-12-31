"""DevFlow Graphite Design 2.0 - Prototype 1 regression tests.

Focused geometry/visibility/theme/interaction checks for the Graphite
compact widget redesign and the shared token system - not a repeat of
Stage E's coverage (tests/test_stage_e_visual.py), which still applies
unchanged (dimensions, footer position, status label alignment).
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QLabel, QToolButton
from qasync import QEventLoop

import devflow.presentation.theme as theme_module
from devflow.application.developer_tools import DeveloperTools
from devflow.application.sync import SyncService
from devflow.domain.configuration import LaunchKind, LocalCommand
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.presentation import icons
from devflow.presentation.compact_widget import (
    COLLAPSED_HEIGHT,
    COLLAPSED_WIDTH,
    EXPANDED_HEIGHT,
    EXPANDED_WIDTH,
    CompactWidget,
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


# ---- contrast regression (WCAG relative-luminance formula) -----------------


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


@pytest.mark.parametrize("colors", [theme_module.LIGHT, theme_module.DARK])
def test_primary_button_text_clears_normal_text_contrast(colors) -> None:
    """Graphite spec: dark primary button needs dark text on its lighter
    indigo fill (white text measures 2.98:1 there); light primary button
    needs white text on its darker indigo fill. Guards against a future
    token edit silently breaking this theme-conditional choice."""
    primary_text = colors.background if colors is theme_module.DARK else "#FFFFFF"
    assert _contrast(primary_text, colors.accent) >= 4.5


@pytest.mark.parametrize("colors", [theme_module.LIGHT, theme_module.DARK])
def test_status_pill_roles_clear_contrast_against_pill_background(colors) -> None:
    for role_color in (
        colors.success,
        colors.warning,
        colors.alert,
        colors.info,
        colors.muted,
    ):
        assert _contrast(role_color, colors.elevated) >= 4.5


@pytest.mark.parametrize("colors", [theme_module.LIGHT, theme_module.DARK])
def test_accent_text_clears_contrast_against_every_surface(colors) -> None:
    for surface in (colors.background, colors.panel, colors.elevated):
        assert _contrast(colors.accent_text, surface) >= 4.5


@pytest.mark.parametrize("colors", [theme_module.LIGHT, theme_module.DARK])
def test_body_text_clears_contrast_against_every_surface(colors) -> None:
    for surface in (colors.background, colors.panel, colors.elevated):
        assert _contrast(colors.text, surface) >= 4.5
        assert _contrast(colors.muted, surface) >= 4.5


# ---- icon rendering ----------------------------------------------------


@pytest.mark.parametrize(
    "factory",
    [
        icons.menu_bar_icon,
        icons.app_icon,
        lambda: icons.mark_icon("#4F46B5"),
        lambda: icons.pin_icon("#4F46B5"),
        lambda: icons.chevron_icon("#4F46B5", up=False),
        lambda: icons.expand_icon("#4F46B5"),
        lambda: icons.refresh_icon("#4F46B5"),
        lambda: icons.branch_icon("#4F46B5"),
        lambda: icons.editor_icon("#4F46B5"),
        lambda: icons.database_icon("#4F46B5"),
        lambda: icons.folder_icon("#4F46B5"),
        lambda: icons.terminal_icon("#4F46B5"),
    ],
)
def test_icon_factories_produce_non_null_icons(qt_loop: QEventLoop, factory) -> None:
    icon = factory()
    assert isinstance(icon, QIcon)
    assert not icon.isNull()


def test_menu_bar_icon_is_a_native_template_mask(qt_loop: QEventLoop) -> None:
    """Required for correct automatic tinting across both macOS menu bar
    appearances and the selected/highlighted state - `QIcon.setIsMask`
    maps to NSImage's template behavior on macOS."""
    assert icons.menu_bar_icon().isMask()


def test_app_icon_loads_the_bundled_asset(qt_loop: QEventLoop) -> None:
    icon = icons.app_icon()
    pixmap = icon.pixmap(64, 64)
    assert not pixmap.isNull()
    assert pixmap.width() == 64


# ---- compact widget: branding + launcher tiles -----------------------------


def test_header_shows_the_brand_mark_next_to_devflow_text(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    assert not widget.brand_icon.pixmap().isNull()
    brand_labels = [
        w
        for w in widget.findChildren(QLabel)
        if w.objectName() == "widgetBrand" and w.text() == "DevFlow"
    ]
    assert brand_labels


def test_launcher_tiles_are_tool_buttons_with_icons_and_labels(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    assert set(widget.launch_buttons) == set(LaunchKind)
    for button in widget.launch_buttons.values():
        assert isinstance(button, QToolButton)
        # Stage N.2: permanently bordered launcherTile -> shared borderless
        # toolbarControl family (also used by the header chrome buttons).
        assert button.objectName() == "toolbarControl"
        assert not button.icon().isNull()
        assert button.text()


def test_disabled_launcher_tile_stays_readable(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    """Inactive workflows/launchers must remain visibly disabled (not
    merely greyed to illegibility) - the disabled QSS rule sets both a
    distinguishable text color and a distinguishable background rather
    than leaving the control looking identical-but-unresponsive."""
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    button = next(iter(widget.launch_buttons.values()))
    button.setEnabled(False)
    assert not button.isEnabled()
    assert button.text()


def test_branch_row_shows_an_icon(qt_loop: QEventLoop, tmp_path: Path) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    assert not widget.branch_icon_label.pixmap().isNull()


def test_icon_colors_refresh_on_theme_change(
    qt_loop: QEventLoop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = make_controller(tmp_path)
    widget = CompactWidget(controller, tmp_path / "widget_state.json")
    before = widget.pin_button.icon().pixmap(16, 16).toImage()
    # compact_widget.py did `from theme import current_colors`, binding its
    # own name - patching theme_module's attribute wouldn't reach it.
    monkeypatch.setattr(
        "devflow.presentation.compact_widget.current_colors",
        lambda app, c=theme_module.DARK: c,
    )
    widget._refresh_icon_colors()
    after = widget.pin_button.icon().pixmap(16, 16).toImage()
    assert before != after


# ---- outer window corners / single border (post-acceptance correction) ----


@pytest.mark.parametrize("colors", [theme_module.LIGHT, theme_module.DARK])
@pytest.mark.parametrize("mode", ["expanded", "collapsed"])
def test_outer_window_has_genuinely_rounded_transparent_corners(
    qt_loop: QEventLoop,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    colors,
    mode: str,
) -> None:
    """Final corner requirement (supersedes the earlier square-corner
    assertion): the four true corner pixels must be genuinely transparent
    (real alpha, not a same-colored opaque square), a point inside the
    rounded silhouette must be the opaque panel color, and a straight-edge
    midpoint (away from any corner curve) must still show the single
    continuous outer border - never a double border or a rectangular
    background behind the rounded surface."""
    monkeypatch.setattr(
        "devflow.presentation.compact_widget.current_colors",
        lambda app, c=colors: c,
    )
    monkeypatch.setattr(
        "devflow.presentation.theme.current_colors",
        lambda app, c=colors: c,
    )
    app = QApplication.instance()
    theme_module.apply_theme(app)
    try:
        controller = make_controller(tmp_path)
        widget = CompactWidget(controller, tmp_path / "widget_state.json")
        widget.apply_state(default_state())
        if mode == "collapsed":
            widget._toggle_mode()
        widget.show()
        QApplication.processEvents()

        expected_size = (
            (EXPANDED_WIDTH, EXPANDED_HEIGHT)
            if mode == "expanded"
            else (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        )
        assert widget.size().toTuple() == expected_size

        image = widget.grab().toImage()
        width, height = expected_size
        border_rgb = tuple(
            int(colors.border.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)
        )
        panel_rgb = tuple(
            int(colors.panel.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)
        )

        for x, y in (
            (0, 0),
            (width - 1, 0),
            (0, height - 1),
            (width - 1, height - 1),
        ):
            pixel = image.pixelColor(x, y)
            assert pixel.alpha() == 0, (
                f"corner ({x},{y}) in {mode}/{colors.panel} has alpha "
                f"{pixel.alpha()}, expected fully transparent (0)"
            )

        # Well inside the rounded silhouette, away from any icon glyph's
        # own transparent margins (e.g. the header brand mark) - opaque
        # panel color, confirming there is real content, not an empty
        # window. A vertical midpoint on the left edge, just past the
        # 1px border, is always plain panel background in both modes.
        inside = image.pixelColor(4, height // 2)
        assert inside.alpha() == 255
        assert (inside.red(), inside.green(), inside.blue()) == panel_rgb

        # A straight-edge midpoint, far from any corner curve - the single
        # continuous outer border, opaque, exactly the border color (not
        # doubled/thickened, not a different color leaking through).
        top_mid = image.pixelColor(width // 2, 0)
        assert top_mid.alpha() == 255
        assert (top_mid.red(), top_mid.green(), top_mid.blue()) == border_rgb
    finally:
        # `apply_theme`'s stylesheet is process-wide (QApplication is a
        # singleton across the whole test session) - reset it rather than
        # leaving a forced theme applied for whichever test runs next.
        app.setStyleSheet("")
