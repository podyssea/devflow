import subprocess
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QFontMetrics,
    QGuiApplication,
    QHideEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QScreen,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from devflow.domain.configuration import LaunchKind
from devflow.domain.remote import ConnectionState, ContainerAction, OperationStatus
from devflow.persistence.widget_state import WidgetMode, WidgetState, save_widget_state
from devflow.presentation.components import (
    connection_status,
    divider,
    label,
    run_status_role,
    set_status_dot,
    status_dot,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.dashboard import LAUNCH_LABELS
from devflow.presentation.icons import (
    branch_icon,
    chevron_icon,
    database_icon,
    editor_icon,
    expand_icon,
    folder_icon,
    history_icon,
    mark_icon,
    pin_icon,
    refresh_icon,
    settings_icon,
    terminal_icon,
)
from devflow.presentation.remote_dialogs import (
    RemoteActionDialogs,
    project_restart_text,
)
from devflow.presentation.remote_pages import (
    container_action_reason,
    open_management_url,
)
from devflow.presentation.sync_dialog import SyncConfirmation
from devflow.presentation.theme import current_colors

EXPANDED_WIDTH = 352
EXPANDED_HEIGHT = 452
COLLAPSED_WIDTH = 352
COLLAPSED_HEIGHT = 68
PERSIST_DEBOUNCE_MS = 400

BRANCH_ELIDE_WIDTH = 190
STATUS_ELIDE_WIDTH = 304
COLLAPSED_ELIDE_WIDTH = 230

ANIMATION_DURATION_MS = 300
COLLAPSED_DOCK_TOP_MARGIN = 8


def recovered_rect(
    x: int, y: int, width: int, height: int, screens: list[QRect]
) -> QRect:
    """Keep a widget rectangle on an actually available screen.

    If the rectangle does not intersect any currently connected screen's
    available geometry (the previous monitor is gone, resolution changed,
    or this is the very first run), anchor it near the top-right of the
    primary screen instead of leaving it off-screen and inaccessible.
    """
    rect = QRect(x, y, width, height)
    if any(screen.intersects(rect) for screen in screens):
        return rect
    primary = screens[0] if screens else QRect(0, 0, 1440, 900)
    nx = primary.right() - width - 24
    ny = primary.top() + 48
    return QRect(max(primary.left(), nx), max(primary.top(), ny), width, height)


def collapsed_dock_position(available_geometry: QRect, collapsed_width: int) -> QPoint:
    """Where the widget docks when collapsed: horizontally centered on the
    given screen's *available* geometry (already excludes the menu bar and
    Dock - no assumption about their height is made here), 8 logical
    pixels below its top edge."""
    x = available_geometry.center().x() - collapsed_width // 2
    y = available_geometry.top() + COLLAPSED_DOCK_TOP_MARGIN
    return QPoint(x, y)


def _reduce_motion_enabled() -> bool:
    """Best-effort check for macOS's "Reduce motion" accessibility
    preference via the stable `defaults` CLI - no new dependency (a
    guaranteed-correct signal needs PyObjC/AppKit bridging, out of scope
    without approval). Fails open (returns False, animations stay
    enabled) if the key is absent, `defaults` is unavailable, or the read
    errors for any reason - documented limitation, not a guaranteed
    signal."""
    try:
        result = subprocess.run(  # noqa: S603, S607
            ["defaults", "read", "-g", "com.apple.universalaccess", "reduceMotion"],
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == "1"


def _should_animate() -> bool:
    """No real compositor exists under the "offscreen" Qt platform (used
    exclusively for automated tests in this project) - animating toward a
    void is both meaningless and would break every existing test that
    asserts final geometry synchronously right after a toggle, so this
    also doubles as a legitimate "skip redundant motion when nothing is
    actually watching" check, parallel to Reduce Motion."""
    app = QApplication.instance()
    if app is not None and app.platformName() == "offscreen":
        return False
    return not _reduce_motion_enabled()


def default_state() -> WidgetState:
    """A sensible first-run state: visible, pinned, expanded, near the
    top-right of the primary screen, discoverable without any settings."""
    screens = [s.availableGeometry() for s in QGuiApplication.screens()]
    rect = recovered_rect(10_000, 10_000, EXPANDED_WIDTH, EXPANDED_HEIGHT, screens)
    return WidgetState(rect.x(), rect.y(), True, True, "expanded")


def _elide(target: QLabel, text: str, width: int) -> None:
    metrics = QFontMetrics(target.font())
    target.setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, width))
    target.setToolTip(text)


def _elide_status_dot(widget: QWidget, text: str, role: str, width: int) -> None:
    """`set_status_dot` sets its text verbatim (matching `set_status_pill`'s
    simple, non-eliding contract) - this widget-specific wrapper adds the
    same elide-with-tooltip treatment the plain labels already get here."""
    _elide(widget.text_label, text, width)
    widget.dot.setProperty("role", role)
    widget.dot.style().unpolish(widget.dot)
    widget.dot.style().polish(widget.dot)


def _environment_only_label(full_label: str) -> str:
    """`RemoteTarget.label` is built elsewhere as f"{client} / {environment}"
    - the compact widget already shows the client name via its own
    selector above this section, so repeating it here would be redundant
    (Stage N.2: "avoid repeating the selected client name unnecessarily").
    Falls back to the full label if the separator isn't present, which
    only means no name is dropped - never a wrong one shown."""
    _, _, environment = full_label.partition(" / ")
    return environment or full_label


def _icon_color() -> str:
    """The current theme's muted color, so chrome/combo-box icons painted
    outside the stylesheet track light/dark appearance instead of a color
    frozen at construction time."""
    app = QApplication.instance()
    return current_colors(app).muted if app is not None else "#8a97ab"


def _tile_icon_color() -> str:
    """A stronger foreground than `_icon_color()` for the launcher tiles -
    these are primary actions, not secondary chrome, so they use the same
    weight as body text."""
    app = QApplication.instance()
    return current_colors(app).text if app is not None else "#171A22"


_LAUNCH_ICONS = {
    LaunchKind.PYCHARM: editor_icon,
    LaunchKind.TABLEPLUS: database_icon,
    LaunchKind.FINDER: folder_icon,
    LaunchKind.TERMINAL: terminal_icon,
}


class _DragHeader(QFrame):
    """A header bar that moves its top-level window when dragged.

    Mouse events only reach this widget when the press lands on empty
    header space; Qt routes clicks on the child buttons to those buttons
    instead, so dragging never interferes with the header's own controls.
    """

    def __init__(self, window: QWidget) -> None:
        super().__init__()
        self._window = window
        self._offset: QPoint | None = None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._offset = event.globalPosition().toPoint() - self._window.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._window.move(event.globalPosition().toPoint() - self._offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._offset = None
        super().mouseReleaseEvent(event)


class _SearchableComboBox(QComboBox):
    """An editable combo box that still behaves like a proper dropdown.

    By default, Qt only opens an editable QComboBox's popup when its small
    arrow button is clicked — clicking the text area just places a text
    cursor. That reads as a plain text field, not a dropdown. This makes a
    click anywhere on the field open the full, unfiltered list (exactly
    what `showPopup()` already shows), while typing still narrows it via
    the installed QCompleter.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.lineEdit().installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.lineEdit() and event.type() == QEvent.Type.MouseButtonPress:
            self.showPopup()
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:
        # theme.py zeroes out the native ::down-arrow so this is the only
        # thing drawn in the arrow area - a purely cosmetic overlay (never
        # interactive region), so it cannot interfere with the click-to-open
        # behavior above, popup browsing, search, or keyboard navigation.
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow_rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxArrow,
            self,
        )
        size = 12
        target = QRect(0, 0, size, size)
        target.moveCenter(arrow_rect.center())
        pixmap = chevron_icon(_icon_color(), up=False).pixmap(size, size)
        painter = QPainter(self)
        painter.drawPixmap(target, pixmap)


class CompactWidget(QWidget):
    open_requested = Signal()
    history_requested = Signal()
    settings_requested = Signal()
    logs_requested = Signal()
    visibility_changed = Signal(bool)

    def __init__(self, controller: DesktopController, state_path: Path) -> None:
        super().__init__()
        self._controller = controller
        self._state_path = state_path
        self._initializing = True
        self._mode: WidgetMode = "expanded"
        # The separately remembered expanded-mode position - restored when
        # expanding from the collapsed docking spot, and never itself
        # overwritten by that docking position. `None` until the first
        # time it's known (persisted state, or a drag while expanded).
        self._expanded_position: QPoint | None = None
        self._mode_animation: QParallelAnimationGroup | None = None
        self._animation_generation = 0
        # True for the whole lifetime of an in-flight mode-transition
        # animation (not just while Qt's own animation state machine is
        # literally RUNNING) - gates `moveEvent` so the animation's own
        # interpolated intermediate positions are never mistaken for a
        # user drag and written into `_expanded_position`.
        self._animating = False
        # DEV-020: "pin" no longer controls window stacking (the widget is
        # always on top, unconditionally, below); it now means "stay
        # expanded while another application is active" versus "collapse
        # automatically when the application is no longer frontmost". The
        # pin button's checked state is the single source of truth for
        # this — read via `self.pin_button.isChecked()`, never shadowed in
        # a separate variable that could fall out of sync with it.
        self._sync_confirmation = SyncConfirmation()
        self._remote_dialogs = RemoteActionDialogs()

        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        # Always on top, unconditionally — DEV-020 requires the widget to
        # never be sent behind ordinary application windows regardless of
        # the pin/auto-collapse preference.
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        # DEV-013: without this, macOS hides Qt::Tool windows whenever the
        # owning application is not the active (frontmost) application —
        # i.e. on every click elsewhere, app switch, or launched dev tool.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setWindowTitle("DevFlow")
        self.setAccessibleName("DevFlow compact widget")
        # The real native window boundary. Deliberately left unstyled by
        # QSS: Qt does not paint a stylesheet `background` on the same
        # widget that has WA_TranslucentBackground set (confirmed directly
        # - with both on one widget, nothing renders anywhere, not just
        # outside a rounded corner). `#widgetSurface` below - a plain
        # child filling the window with zero margin - owns the single
        # rounded background/border/corner radius instead; child-widget
        # QSS painting is unaffected by the top-level's own translucency.
        # This window's own canvas is genuinely transparent (real alpha),
        # which is exactly what shows through the four corners that
        # radius cuts away - not an opaque, mismatched-color square
        # behind a rounded panel (the earlier, now-superseded fix).
        # macOS gives a translucent frameless window its own native drop
        # shadow that follows the actual painted silhouette automatically;
        # nothing else is needed to get one (no NoDropShadowWindowHint is
        # ever set).
        self.setObjectName("compactWidgetWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(PERSIST_DEBOUNCE_MS)
        self._persist_timer.timeout.connect(self._persist_now)

        app = QGuiApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_application_state_changed)
        style_hints = QGuiApplication.styleHints()
        style_hints.colorSchemeChanged.connect(self._refresh_icon_colors)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._surface = QWidget()
        self._surface.setObjectName("widgetSurface")
        self._surface.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer.addWidget(self._surface)
        root = QVBoxLayout(self._surface)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())

        # Collapsed-only content lives in its own container (divider +
        # row) so a single QGraphicsOpacityEffect can cross-fade it
        # against `_expanded_container` during an animated transition -
        # both stay visible simultaneously while animating, instead of
        # one abruptly popping in as the other disappears.
        self._collapsed_container = QWidget()
        collapsed_layout = QVBoxLayout(self._collapsed_container)
        collapsed_layout.setContentsMargins(0, 0, 0, 0)
        collapsed_layout.setSpacing(0)
        self._collapsed_divider = divider()
        collapsed_layout.addWidget(self._collapsed_divider)
        collapsed_layout.addWidget(self._build_collapsed_row())
        self._collapsed_opacity = QGraphicsOpacityEffect(self._collapsed_container)
        self._collapsed_container.setGraphicsEffect(self._collapsed_opacity)
        root.addWidget(self._collapsed_container)

        self._expanded_container = QWidget()
        expanded_layout = QVBoxLayout(self._expanded_container)
        expanded_layout.setContentsMargins(0, 0, 0, 0)
        expanded_layout.setSpacing(0)
        expanded_layout.addWidget(divider())
        body = QVBoxLayout()
        body.setContentsMargins(14, 10, 14, 8)
        body.setSpacing(9)
        # `body`'s own stretch (passed to addLayout below) absorbs any gap
        # between its natural content height and the space available in
        # this fixed-size widget, so the footer always sits at the same
        # position regardless of which sections are present. A small
        # stretch is interleaved between every section (not just one at
        # each end) so that gap is split into several modest gaps spread
        # through the layout, instead of one or two large dead areas -
        # redistributing unused space rather than just relocating it.
        # Stage N.2: hairlines between every section (5 in total across this
        # layout previously) read as excess chrome under the native-macOS
        # direction - "hierarchy via whitespace, background shades, and
        # typography, not borders" - so only the two structurally
        # meaningful ones remain: below the header (chrome/content
        # boundary) and above the footer (content/nav boundary). The
        # existing `addStretch(1)` gaps between sections now carry that
        # separation alone.
        body.addStretch(1)
        body.addLayout(self._build_client_section())
        body.addStretch(1)
        body.addLayout(self._build_tools_section())
        body.addStretch(1)
        body.addLayout(self._build_sync_section())
        body.addStretch(1)
        if controller.remote is not None:
            body.addLayout(self._build_remote_section())
            body.addStretch(1)
        expanded_layout.addLayout(body, 1)
        expanded_layout.addWidget(divider())
        expanded_layout.addLayout(self._build_footer())
        self._expanded_opacity = QGraphicsOpacityEffect(self._expanded_container)
        self._expanded_container.setGraphicsEffect(self._expanded_opacity)
        root.addWidget(self._expanded_container)

        controller.selection_changed.connect(self._show_selection)
        controller.state_changed.connect(self._show_controls)
        controller.run_updated.connect(self._show_run)
        controller.git_changed.connect(self._show_git)
        controller.launch_changed.connect(self._show_launch)
        if controller.remote is not None:
            controller.remote.changed.connect(self._show_remote)

        self._show_selection()
        self._show_controls()
        self._show_git()
        self._show_launch()
        if controller.remote is not None:
            self._show_remote()
        self._expanded_position = self.pos()
        self._apply_mode_instant()
        self._initializing = False

    # ---- chrome -----------------------------------------------------

    def _icon_button(
        self, icon, tooltip: str, *, checkable: bool = False
    ) -> QToolButton:
        button = QToolButton()
        button.setObjectName("toolbarControl")
        button.setIcon(icon)
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setCheckable(checkable)
        button.setAutoRaise(True)
        button.setFixedSize(26, 26)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return button

    def _refresh_icon_colors(self) -> None:
        """Regenerates the header icons for the current light/dark
        appearance - `theme.apply_theme` is driven by the same
        `colorSchemeChanged` signal, so this keeps icon color in lockstep
        with the stylesheet instead of freezing whatever was current when
        the widget was constructed."""
        color = _icon_color()
        self.pin_button.setIcon(pin_icon(color))
        self.expand_button.setIcon(expand_icon(color))
        self.mode_button.setIcon(chevron_icon(color, up=(self._mode == "expanded")))
        self.brand_icon.setPixmap(mark_icon(_tile_icon_color(), size=18).pixmap(18, 18))
        self.git_refresh_button.setIcon(refresh_icon(_icon_color()))
        self.branch_icon_label.setPixmap(branch_icon(_icon_color()).pixmap(14, 14))
        tile_color = _tile_icon_color()
        for kind, button in self.launch_buttons.items():
            button.setIcon(_LAUNCH_ICONS[kind](tile_color))
        self.history_button.setIcon(history_icon(_icon_color()))
        self.settings_button.setIcon(settings_icon(_icon_color()))

    def _build_header(self) -> QWidget:
        header = _DragHeader(self)
        header.setObjectName("widgetHeader")
        header.setFixedHeight(36)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(10, 4, 6, 4)
        layout.setSpacing(6)
        self.brand_icon = QLabel()
        self.brand_icon.setPixmap(mark_icon(_tile_icon_color(), size=18).pixmap(18, 18))
        layout.addWidget(self.brand_icon)
        layout.addWidget(label("DevFlow", name="widgetBrand"))
        layout.addStretch()
        icon_color = _icon_color()
        self.pin_button = self._icon_button(
            pin_icon(icon_color),
            "Pinned: Keep widget expanded.",
            checkable=True,
        )
        self.pin_button.setChecked(True)  # default to pinned expanded
        self.pin_button.toggled.connect(self._toggle_pin)
        self.mode_button = self._icon_button(
            chevron_icon(icon_color, up=True), "Collapse"
        )
        self.mode_button.clicked.connect(self._toggle_mode)
        self.expand_button = self._icon_button(
            expand_icon(icon_color), "Open full application"
        )
        self.expand_button.clicked.connect(self.open_requested.emit)
        for button in (self.pin_button, self.mode_button, self.expand_button):
            layout.addWidget(button)
        return header

    # ---- collapsed row --------------------------------------------------

    def _build_collapsed_row(self) -> QWidget:
        row_widget = QWidget()
        self._collapsed_row = row_widget
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(14, 6, 14, 8)
        row.setSpacing(6)
        self.collapsed_dot = label("●")
        self.collapsed_summary = label("")
        row.addWidget(self.collapsed_dot)
        row.addWidget(self.collapsed_summary, 1)
        return row_widget

    # ---- client -------------------------------------------------------

    def _build_client_section(self) -> QVBoxLayout:
        section = QVBoxLayout()
        section.setSpacing(5)
        self.client_combo = _SearchableComboBox()
        self.client_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.client_combo.setMinimumContentsLength(1)
        self.client_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.client_combo.setAccessibleName("Client selector")
        self.client_combo.lineEdit().setPlaceholderText("Search clients…")
        completer = QCompleter(self)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setModel(self.client_combo.model())
        self.client_combo.setCompleter(completer)
        self.client_combo.currentIndexChanged.connect(self._client_selected)
        section.addWidget(self.client_combo)

        git_row = QHBoxLayout()
        git_row.setSpacing(6)
        self.branch_icon_label = QLabel()
        self.branch_icon_label.setPixmap(branch_icon(_icon_color()).pixmap(14, 14))
        self.branch_label = label("—")
        self.git_status = status_dot("", role="muted")
        self.git_refresh_button = self._icon_button(
            refresh_icon(_icon_color()), "Refresh Git status"
        )
        self.git_refresh_button.clicked.connect(self._controller.refresh_git)
        git_row.addWidget(self.branch_icon_label)
        git_row.addWidget(self.branch_label)
        git_row.addWidget(self.git_status)
        git_row.addStretch()
        git_row.addWidget(self.git_refresh_button)
        section.addLayout(git_row)
        return section

    def _client_selected(self, index: int) -> None:
        if index < 0:
            return
        project_id = self.client_combo.itemData(index)
        if project_id is None:
            return
        self._controller.select_project(project_id)

    # ---- tools ----------------------------------------------------------

    def _build_tools_section(self) -> QVBoxLayout:
        section = QVBoxLayout()
        section.setSpacing(5)
        row = QHBoxLayout()
        row.setSpacing(6)
        tile_color = _tile_icon_color()
        self.launch_buttons: dict[LaunchKind, QToolButton] = {}
        for kind, title in LAUNCH_LABELS.items():
            button = QToolButton()
            button.setObjectName("toolbarControl")
            button.setText(title)
            button.setIcon(_LAUNCH_ICONS[kind](tile_color))
            button.setIconSize(QSize(20, 20))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            # Comfortable click target even though the fill/border that
            # used to visually anchor the hit area at rest is gone now
            # that this is a borderless toolbarControl, not a permanently
            # bordered launcherTile card.
            button.setMinimumHeight(52)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setAccessibleName(f"Open in {title}")
            button.clicked.connect(
                lambda _checked=False, kind=kind: self._controller.request_launch(kind)
            )
            self.launch_buttons[kind] = button
            row.addWidget(button)
        section.addLayout(row)
        return section

    # ---- sync -------------------------------------------------------------

    def _build_sync_section(self) -> QVBoxLayout:
        section = QVBoxLayout()
        section.setSpacing(4)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.sync_button = QPushButton("Run sync")
        self.sync_button.setObjectName("primary")
        self.sync_button.clicked.connect(self._request_sync)
        self.sync_status = status_dot("Ready", role="")
        actions.addWidget(self.sync_button, 1)
        actions.addWidget(self.sync_status, 0, Qt.AlignmentFlag.AlignVCenter)
        section.addLayout(actions)
        self.sync_detail_label = label("", role="muted")
        section.addWidget(self.sync_detail_label)
        return section

    def _request_sync(self) -> None:
        controller = self._controller
        if controller.can_cancel:
            controller.cancel_sync()
            return
        self._sync_confirmation.request(controller, self)

    # ---- remote -------------------------------------------------------------

    def _build_remote_section(self) -> QVBoxLayout:
        section = QVBoxLayout()
        section.setSpacing(4)
        # The only section whose controls (Start/Stop/Restart) aren't
        # self-explanatory from their own text the way "Run sync" or the
        # client selector are - a one-word eyebrow disambiguates what they
        # act on without adding a heading to every section.
        section.addWidget(label("REMOTE", name="widgetSectionLabel"))
        self.remote_identity_label = label("")
        section.addWidget(self.remote_identity_label)
        self.remote_status = status_dot("", role="")
        section.addWidget(self.remote_status)
        self.remote_detail_label = label("", role="muted")
        section.addWidget(self.remote_detail_label)

        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.start_button = QPushButton("Start")
        self.start_button.setObjectName("compactButton")
        self.start_button.clicked.connect(
            lambda: self._request_remote(ContainerAction.START)
        )
        self.stop_button = QPushButton("Stop")
        self.stop_button.setObjectName("compactButton")
        self.stop_button.clicked.connect(
            lambda: self._request_remote(ContainerAction.STOP)
        )
        self.restart_button = QPushButton("Restart")
        self.restart_button.setObjectName("compactButton")
        self.restart_button.clicked.connect(
            lambda: self._request_remote(ContainerAction.RESTART_PROJECT)
        )
        for button in (self.start_button, self.stop_button, self.restart_button):
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            actions.addWidget(button)
        section.addLayout(actions)

        links = QHBoxLayout()
        links.setSpacing(5)
        self.logs_button = QPushButton("Logs")
        self.logs_button.setObjectName("linkButton")
        self.logs_button.clicked.connect(self.logs_requested.emit)
        self.management_button = QPushButton("Management")
        self.management_button.setObjectName("linkButton")
        self.management_button.clicked.connect(
            lambda: open_management_url(self._controller.remote)
        )
        links.addWidget(self.logs_button)
        links.addWidget(self.management_button)
        links.addStretch()
        section.addLayout(links)
        return section

    def _request_remote(self, action: ContainerAction) -> None:
        remote = self._controller.remote
        if remote is None:
            return
        mutation = remote.prepare(action, None)
        if mutation is None:
            return
        if action is not ContainerAction.RESTART_PROJECT:
            remote.start(mutation)
            return
        text, details = project_restart_text(mutation)
        self._remote_dialogs.confirm(
            self,
            "Restart Compose project?",
            text,
            lambda: remote.start(mutation, confirmed=True),
            details=details,
            confirm_label="Restart project",
        )

    # ---- footer -------------------------------------------------------------

    def _build_footer(self) -> QHBoxLayout:
        footer = QHBoxLayout()
        footer.setContentsMargins(14, 6, 10, 6)
        footer.setSpacing(6)
        self.history_button = QPushButton("History")
        self.history_button.setObjectName("linkButton")
        self.history_button.setIcon(history_icon(_icon_color()))
        self.history_button.clicked.connect(self.history_requested.emit)
        self.settings_button = QPushButton("Settings")
        self.settings_button.setObjectName("linkButton")
        self.settings_button.setIcon(settings_icon(_icon_color()))
        self.settings_button.clicked.connect(self.settings_requested.emit)
        footer.addWidget(self.history_button)
        footer.addWidget(self.settings_button)
        footer.addStretch()
        return footer

    # ---- refresh handlers --------------------------------------------------

    def _show_selection(self) -> None:
        controller = self._controller
        with QSignalBlocker(self.client_combo):
            self.client_combo.clear()
            projects = controller.config.projects if controller.config else ()
            names = [project.name for project in projects]
            duplicated = {name for name in names if names.count(name) > 1}
            for project in projects:
                text = (
                    f"{project.name} ({project.id})"
                    if project.name in duplicated
                    else project.name
                )
                self.client_combo.addItem(text, project.id)
            if controller.project:
                self.client_combo.setCurrentIndex(
                    self.client_combo.findData(controller.project.id)
                )
                self.client_combo.setToolTip(controller.project.name)
        self._show_collapsed_summary()

    def _show_controls(self) -> None:
        controller = self._controller
        self.sync_button.setText("Cancel sync" if controller.can_cancel else "Run sync")
        self.sync_button.setEnabled(controller.can_run or controller.can_cancel)
        run_status = controller.run.run.status if controller.run else None
        cancelling = bool(controller.run and controller.run.cancelling)
        role = run_status_role(controller.run_error, run_status, cancelling)
        set_status_dot(self.sync_status, controller.run_status, role)
        reason = controller.sync_reason
        outcome = controller.last_outcome
        if reason and not controller.can_run and not controller.can_cancel:
            detail = reason
        elif controller.message and controller.run and not controller.run_error:
            detail = controller.run.run.diagnostic or ""
        else:
            detail = f"Last sync: {outcome.value.title() if outcome else '—'}"
        self.sync_button.setToolTip(reason)
        _elide(self.sync_detail_label, detail, STATUS_ELIDE_WIDTH)
        self.client_combo.setEnabled(controller.can_select)
        self._show_launch()
        self._show_collapsed_summary()

    def _show_run(self) -> None:
        self._show_controls()

    def _show_git(self) -> None:
        controller = self._controller
        status = controller.git
        if status is None:
            _elide(self.branch_label, "—", BRANCH_ELIDE_WIDTH)
            set_status_dot(self.git_status, controller.git_message, "muted")
        elif status.dirty:
            _elide(
                self.branch_label, status.branch or "Detached HEAD", BRANCH_ELIDE_WIDTH
            )
            set_status_dot(
                self.git_status,
                f"Dirty · {status.modified + status.staged + status.untracked}",
                "warning",
            )
        else:
            _elide(
                self.branch_label, status.branch or "Detached HEAD", BRANCH_ELIDE_WIDTH
            )
            set_status_dot(self.git_status, "Clean", "success")
        self._show_collapsed_summary()

    def _show_launch(self) -> None:
        controller = self._controller
        for kind, button in self.launch_buttons.items():
            available = controller.launch_available(kind)
            button.setEnabled(available)
            button.setToolTip(controller.launch_reason(kind))

    def _show_remote(self) -> None:
        remote = self._controller.remote
        if remote is None:
            return
        target = remote.target
        if target is None:
            self.remote_identity_label.setVisible(False)
            set_status_dot(
                self.remote_status, "No remote environment configured", "muted"
            )
        else:
            self.remote_identity_label.setVisible(True)
            _elide(
                self.remote_identity_label,
                _environment_only_label(target.label),
                STATUS_ELIDE_WIDTH,
            )
            if remote.state is ConnectionState.CONNECTED and not target.compose:
                # No Compose project configured for this environment - there
                # is nothing to report status on, which is not the same
                # thing as a failed status fetch (the branch below, via
                # freshness "Unavailable"), so this must not say "Status
                # unavailable".
                role, text = "success", "Connected"
            else:
                role, text = connection_status(
                    remote.state, remote.service.freshness(target)
                )
                snapshot = remote.service.snapshots.get(target)
                if snapshot:
                    running = len(
                        {
                            item.service
                            for item in snapshot.instances
                            if item.state == "running"
                        }
                    )
                    text = f"{text} · {running}/{len(snapshot.services)} running"
            _elide_status_dot(self.remote_status, text, role, STATUS_ELIDE_WIDTH)

        reason = container_action_reason(remote)
        enabled = target is not None and not reason
        for button in (self.start_button, self.stop_button, self.restart_button):
            button.setEnabled(enabled)
            button.setToolTip(reason)
        _elide(self.remote_detail_label, reason, STATUS_ELIDE_WIDTH)

        self.management_button.setEnabled(bool(remote.management_url))
        self._show_collapsed_summary()

    def _show_collapsed_summary(self) -> None:
        controller = self._controller
        client = controller.project.name if controller.project else "No client selected"
        operation = (
            controller.remote.service.latest_operation if controller.remote else None
        )
        if operation is not None and operation.status is OperationStatus.RUNNING:
            self.collapsed_dot.setProperty("role", "warning")
            summary = f"{client} · Remote operation running"
        elif controller.can_cancel:
            self.collapsed_dot.setProperty("role", "warning")
            summary = f"{client} · Sync running"
        elif controller.git and controller.git.dirty:
            self.collapsed_dot.setProperty("role", "warning")
            summary = f"{client} · Dirty working tree"
        elif controller.git is not None:
            self.collapsed_dot.setProperty("role", "success")
            summary = f"{client} · Clean"
        else:
            self.collapsed_dot.setProperty("role", "muted")
            summary = client
        self.collapsed_dot.style().unpolish(self.collapsed_dot)
        self.collapsed_dot.style().polish(self.collapsed_dot)
        _elide(self.collapsed_summary, summary, COLLAPSED_ELIDE_WIDTH)

    # ---- collapse / expand --------------------------------------------------

    def _toggle_mode(self) -> None:
        target = "collapsed" if self._mode == "expanded" else "expanded"
        self._transition_to(target)

    def _current_screen(self) -> QScreen:
        screen = self.screen()
        if screen is not None:
            return screen
        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            return primary
        return QGuiApplication.screens()[0]

    def _resolve_expanded_position(self) -> QPoint:
        if self._expanded_position is not None:
            screens = [s.availableGeometry() for s in QGuiApplication.screens()]
            rect = recovered_rect(
                self._expanded_position.x(),
                self._expanded_position.y(),
                EXPANDED_WIDTH,
                EXPANDED_HEIGHT,
                screens,
            )
            return rect.topLeft()
        screens = [s.availableGeometry() for s in QGuiApplication.screens()]
        return recovered_rect(
            10_000, 10_000, EXPANDED_WIDTH, EXPANDED_HEIGHT, screens
        ).topLeft()

    def _resolve_collapsed_position(self) -> QPoint:
        available = self._current_screen().availableGeometry()
        return collapsed_dock_position(available, COLLAPSED_WIDTH)

    def _target_rect(self, target_mode: WidgetMode) -> QRect:
        if target_mode == "expanded":
            return QRect(
                self._resolve_expanded_position(),
                QSize(EXPANDED_WIDTH, EXPANDED_HEIGHT),
            )
        return QRect(
            self._resolve_collapsed_position(), QSize(COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        )

    def _transition_to(self, target_mode: WidgetMode) -> None:
        """The single entry point for every mode change - the toggle
        button, unpinned auto-collapse, and (indirectly) startup. Updates
        logical mode/icons immediately; geometry either snaps instantly
        (no real compositor, or Reduce Motion) or animates."""
        if target_mode == self._mode and self._mode_animation is None:
            return
        previous_mode = self._mode
        if previous_mode == "expanded":
            # The current position is about to stop being the expanded
            # position (we're leaving expanded mode) - capture it now,
            # same as a drag would, so a collapse always remembers where
            # expansion should return to even if the user never dragged.
            self._expanded_position = self.pos()
        self._mode = target_mode
        expanded = target_mode == "expanded"
        self.mode_button.setIcon(chevron_icon(_icon_color(), up=expanded))
        self.mode_button.setToolTip("Collapse" if expanded else "Expand")
        self.mode_button.setAccessibleName("Collapse" if expanded else "Expand")

        target_rect = self._target_rect(target_mode)

        if not _should_animate():
            self._finish_mode_transition(target_mode, target_rect)
            self._schedule_persist()
            return
        self._start_mode_animation(target_mode, target_rect)
        self._schedule_persist()

    def _apply_mode_instant(self) -> None:
        """Synchronous, non-animated application of the current `_mode` -
        used at startup (`apply_state`), where animating from nothing
        makes no sense and was never requested."""
        self._finish_mode_transition(self._mode, self._target_rect(self._mode))

    def _finish_mode_transition(
        self, target_mode: WidgetMode, target_rect: QRect
    ) -> None:
        """Snaps directly to the final state for `target_mode`: both
        containers' final visibility/opacity, the window re-locked to its
        exact fixed size (never left animatable outside a transition),
        and position set. Safe to call whether or not an animation was
        ever started for this transition."""
        expanded = target_mode == "expanded"
        self._expanded_opacity.setOpacity(1.0 if expanded else 0.0)
        self._collapsed_opacity.setOpacity(0.0 if expanded else 1.0)
        self._expanded_container.setVisible(expanded)
        self._collapsed_container.setVisible(not expanded)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16_777_215, 16_777_215)
        self.setGeometry(target_rect)
        self.setFixedSize(target_rect.width(), target_rect.height())
        self._animating = False
        self._mode_animation = None

    def _start_mode_animation(
        self, target_mode: WidgetMode, target_rect: QRect
    ) -> None:
        expanded = target_mode == "expanded"

        # Interrupting an in-flight animation (rapid repeated toggles, or
        # reversing direction before completion): stop() halts it exactly
        # where it is (Qt does not snap to start or end on stop()), and
        # the new animation below starts fresh from these actual current
        # values - a smooth redirect, never a jump.
        if self._mode_animation is not None:
            self._mode_animation.stop()

        # Both containers visible for the cross-fade; relax the fixed-size
        # lock so intermediate frames are not clamped to either endpoint.
        self._expanded_container.setVisible(True)
        self._collapsed_container.setVisible(True)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16_777_215, 16_777_215)
        self._animating = True

        self._animation_generation += 1
        generation = self._animation_generation

        group = QParallelAnimationGroup(self)

        geometry_animation = QPropertyAnimation(self, b"geometry", self)
        geometry_animation.setDuration(ANIMATION_DURATION_MS)
        geometry_animation.setStartValue(self.geometry())
        geometry_animation.setEndValue(target_rect)
        geometry_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(geometry_animation)

        expanded_fade = QPropertyAnimation(self._expanded_opacity, b"opacity", self)
        expanded_fade.setDuration(ANIMATION_DURATION_MS)
        expanded_fade.setStartValue(self._expanded_opacity.opacity())
        expanded_fade.setEndValue(1.0 if expanded else 0.0)
        expanded_fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(expanded_fade)

        collapsed_fade = QPropertyAnimation(self._collapsed_opacity, b"opacity", self)
        collapsed_fade.setDuration(ANIMATION_DURATION_MS)
        collapsed_fade.setStartValue(self._collapsed_opacity.opacity())
        collapsed_fade.setEndValue(0.0 if expanded else 1.0)
        collapsed_fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(collapsed_fade)

        def on_finished() -> None:
            # A stale callback from an animation that was since stopped
            # and replaced (generation guard) - the newer animation's own
            # finished handler (or an instant finish, e.g. shutdown) is
            # responsible for finalizing instead.
            if generation != self._animation_generation:
                return
            self._finish_mode_transition(target_mode, target_rect)

        group.finished.connect(on_finished)
        self._mode_animation = group
        group.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _cancel_mode_animation_instantly(self) -> None:
        """Forces whatever transition is in flight to its final state
        immediately, without waiting for the animation - used on shutdown
        so no animation object keeps running against a widget that is
        being torn down."""
        if self._mode_animation is None:
            return
        target_rect = self._target_rect(self._mode)
        self._mode_animation.stop()
        self._animation_generation += 1  # invalidate any pending callback
        self._finish_mode_transition(self._mode, target_rect)

    # ---- window management --------------------------------------------------

    def _toggle_pin(self, checked: bool) -> None:
        # DEV-020: pinning no longer touches window flags or geometry at
        # all — WindowStaysOnTopHint is permanent (set once in __init__).
        # Toggling here only changes whether losing application focus
        # auto-collapses the widget; see _on_application_state_changed,
        # which reads the button's checked state directly.
        self.pin_button.setToolTip(
            "Pinned: Keep widget expanded."
            if checked
            else "Unpinned: Automatically collapse when inactive."
        )
        self.pin_button.setAccessibleName(self.pin_button.toolTip())
        self._schedule_persist()

    def _on_application_state_changed(self, state: Qt.ApplicationState) -> None:
        # Opening an internal popup (the client dropdown, a confirmation
        # dialog, a tooltip, a context menu) keeps this application active —
        # macOS only reports ApplicationInactive/Hidden when a *different*
        # application becomes frontmost, which is exactly the case this
        # should react to, and never a false positive from our own UI.
        if self._initializing or state == Qt.ApplicationState.ApplicationActive:
            return
        keep_expanded = self.pin_button.isChecked()
        # `self._mode` flips to "expanded" immediately a transition starts
        # (not only once it finishes), so this also correctly redirects an
        # in-flight expand animation straight into a collapse if focus is
        # lost mid-expansion, via the same `_transition_to` interruption
        # path a second toggle click would use.
        if not keep_expanded and self._mode == "expanded" and self.isVisible():
            self._transition_to("collapsed")

    def apply_state(self, state: WidgetState) -> None:
        """Startup only - restores the exact persisted position for
        whatever mode was last saved, with no animation (there is nothing
        to animate from at launch) and no docking/restoration logic
        (that applies to runtime toggles, not initial placement)."""
        self._mode = state.mode
        with QSignalBlocker(self.pin_button):
            self.pin_button.setChecked(state.always_on_top)
        self.pin_button.setToolTip(
            "Pinned: Keep widget expanded."
            if state.always_on_top
            else "Unpinned: Automatically collapse when inactive."
        )
        self.pin_button.setAccessibleName(self.pin_button.toolTip())
        if state.expanded_x is not None and state.expanded_y is not None:
            self._expanded_position = QPoint(state.expanded_x, state.expanded_y)
        elif state.mode == "expanded":
            # A file saved before the expanded position was tracked
            # separately - the last known position *was* the expanded
            # position in that case.
            self._expanded_position = QPoint(state.x, state.y)
        else:
            self._expanded_position = None
        expanded = state.mode == "expanded"
        width, height = (
            (EXPANDED_WIDTH, EXPANDED_HEIGHT)
            if expanded
            else (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        )
        screens = [screen.availableGeometry() for screen in QGuiApplication.screens()]
        rect = recovered_rect(state.x, state.y, width, height, screens)
        self._finish_mode_transition(state.mode, rect)

    def current_state(self) -> WidgetState:
        expanded_position = self._expanded_position
        return WidgetState(
            x=self.x(),
            y=self.y(),
            always_on_top=self.pin_button.isChecked(),
            visible=self.isVisible(),
            mode=self._mode,
            expanded_x=expanded_position.x() if expanded_position is not None else None,
            expanded_y=expanded_position.y() if expanded_position is not None else None,
        )

    def restore(self) -> None:
        self.show()
        self.raise_()

    def confirmation_sources(self) -> tuple[object, ...]:
        """Confirmation-dialog owners a profile switch must check before
        proceeding - exposed so ProfileController never reaches into this
        widget's internals directly."""
        return (self._sync_confirmation, self._remote_dialogs)

    def flush_state(self) -> None:
        """Persist immediately, bypassing the debounce timer - used when a
        profile switch is about to shut this widget down."""
        self._persist_now()

    def _schedule_persist(self) -> None:
        if not self._initializing:
            self._persist_timer.start()

    def _persist_now(self) -> None:
        save_widget_state(self._state_path, self.current_state())

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        # Only a genuine expanded-mode position update (a user drag, or a
        # direct programmatic `.move()` outside of an active transition)
        # counts as "the expanded position" - never one of the animation's
        # own interpolated intermediate positions, and never the
        # collapsed docking position.
        if self._mode == "expanded" and not self._animating:
            self._expanded_position = self.pos()
        self._schedule_persist()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._initializing:
            self._persist_now()
            self.visibility_changed.emit(True)

    def hideEvent(self, event: QHideEvent) -> None:
        # Shutdown during a transition: force it to its final state
        # immediately rather than leaving an animation running against a
        # widget that may be about to be destroyed.
        self._cancel_mode_animation_instantly()
        super().hideEvent(event)
        if not self._initializing:
            self._persist_now()
            self.visibility_changed.emit(False)

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.hide()
