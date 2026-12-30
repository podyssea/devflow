from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRect,
    QSignalBlocker,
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
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QFrame,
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
from devflow.domain.remote import ContainerAction, OperationStatus
from devflow.persistence.widget_state import WidgetMode, WidgetState, save_widget_state
from devflow.presentation.components import (
    divider,
    label,
    run_status_role,
    set_status_pill,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.dashboard import LAUNCH_LABELS
from devflow.presentation.icons import chevron_icon, expand_icon, pin_icon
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


def _icon_color() -> str:
    """The current theme's muted color, so chrome/combo-box icons painted
    outside the stylesheet track light/dark appearance instead of a color
    frozen at construction time."""
    app = QApplication.instance()
    return current_colors(app).muted if app is not None else "#8a97ab"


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
        outer.addWidget(self._surface)
        root = QVBoxLayout(self._surface)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())
        self._collapsed_divider = divider()
        root.addWidget(self._collapsed_divider)
        root.addWidget(self._build_collapsed_row())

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
        # position regardless of which sections are present. The matching
        # stretches at the top and bottom of `body` itself then split that
        # same gap evenly above and below the content, instead of leaving
        # it as one dead area in a single spot - redistributing unused
        # space rather than just relocating it.
        body.addStretch(1)
        body.addLayout(self._build_client_section())
        body.addWidget(divider())
        body.addLayout(self._build_tools_section())
        body.addWidget(divider())
        body.addLayout(self._build_sync_section())
        if controller.remote is not None:
            body.addWidget(divider())
            body.addLayout(self._build_remote_section())
        body.addStretch(1)
        expanded_layout.addLayout(body, 1)
        expanded_layout.addWidget(divider())
        expanded_layout.addLayout(self._build_footer())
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
        self._apply_mode()
        self._initializing = False

    # ---- chrome -----------------------------------------------------

    def _icon_button(
        self, icon, tooltip: str, *, checkable: bool = False
    ) -> QToolButton:
        button = QToolButton()
        button.setObjectName("chromeButton")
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

    def _build_header(self) -> QWidget:
        header = _DragHeader(self)
        header.setObjectName("widgetHeader")
        header.setFixedHeight(34)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(10, 4, 6, 4)
        layout.setSpacing(2)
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
        self.branch_label = label("—")
        self.git_chip = label("", role="muted")
        self.git_refresh_button = QPushButton("Refresh")
        self.git_refresh_button.setObjectName("compactButton")
        self.git_refresh_button.setAccessibleName("Refresh Git status")
        self.git_refresh_button.clicked.connect(self._controller.refresh_git)
        git_row.addWidget(self.branch_label)
        git_row.addWidget(self.git_chip)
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
        row.setSpacing(5)
        self.launch_buttons: dict[LaunchKind, QPushButton] = {}
        for kind, title in LAUNCH_LABELS.items():
            button = QPushButton(title)
            button.setObjectName("compactButton")
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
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
        self.sync_status_label = label("Ready", name="status")
        actions.addWidget(self.sync_button, 1)
        actions.addWidget(self.sync_status_label, 0, Qt.AlignmentFlag.AlignVCenter)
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
        self.remote_status_label = label("")
        section.addWidget(self.remote_status_label)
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
        self.history_button.clicked.connect(self.history_requested.emit)
        self.settings_button = QPushButton("Settings")
        self.settings_button.setObjectName("linkButton")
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
        set_status_pill(self.sync_status_label, controller.run_status, role)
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
            self.git_chip.setText(controller.git_message)
            self.git_chip.setProperty("role", "muted")
        elif status.dirty:
            _elide(
                self.branch_label, status.branch or "Detached HEAD", BRANCH_ELIDE_WIDTH
            )
            self.git_chip.setText(
                f"Dirty · {status.modified + status.staged + status.untracked}"
            )
            self.git_chip.setProperty("role", "warning")
        else:
            _elide(
                self.branch_label, status.branch or "Detached HEAD", BRANCH_ELIDE_WIDTH
            )
            self.git_chip.setText("Clean")
            self.git_chip.setProperty("role", "success")
        self.git_chip.style().unpolish(self.git_chip)
        self.git_chip.style().polish(self.git_chip)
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
            _elide(
                self.remote_status_label,
                "No remote environment configured",
                STATUS_ELIDE_WIDTH,
            )
        else:
            snapshot = remote.service.snapshots.get(target)
            text = f"{target.label} · {remote.state.value}"
            if snapshot:
                running = len(
                    {
                        item.service
                        for item in snapshot.instances
                        if item.state == "running"
                    }
                )
                text += (
                    f" · {running}/{len(snapshot.services)} running "
                    f"({remote.service.freshness(target).lower()})"
                )
            elif target.compose:
                text += " · Status unavailable"
            _elide(self.remote_status_label, text, STATUS_ELIDE_WIDTH)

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
        self._mode = "collapsed" if self._mode == "expanded" else "expanded"
        self._apply_mode()
        self._schedule_persist()

    def _apply_mode(self) -> None:
        expanded = self._mode == "expanded"
        self._expanded_container.setVisible(expanded)
        self._collapsed_row.setVisible(not expanded)
        self._collapsed_divider.setVisible(not expanded)
        self.mode_button.setIcon(chevron_icon(_icon_color(), up=expanded))
        self.mode_button.setToolTip("Collapse" if expanded else "Expand")
        self.mode_button.setAccessibleName("Collapse" if expanded else "Expand")
        width, height = (
            (EXPANDED_WIDTH, EXPANDED_HEIGHT)
            if expanded
            else (COLLAPSED_WIDTH, COLLAPSED_HEIGHT)
        )
        anchor = self.pos()
        self.setFixedSize(width, height)
        screens = [screen.availableGeometry() for screen in QGuiApplication.screens()]
        rect = recovered_rect(anchor.x(), anchor.y(), width, height, screens)
        self.move(rect.topLeft())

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
        if not keep_expanded and self._mode == "expanded" and self.isVisible():
            self._mode = "collapsed"
            self._apply_mode()
            self._schedule_persist()

    def apply_state(self, state: WidgetState) -> None:
        self._mode = state.mode
        with QSignalBlocker(self.pin_button):
            self.pin_button.setChecked(state.always_on_top)
        self.pin_button.setToolTip(
            "Pinned: Keep widget expanded."
            if state.always_on_top
            else "Unpinned: Automatically collapse when inactive."
        )
        self.pin_button.setAccessibleName(self.pin_button.toolTip())
        self._apply_mode()
        screens = [screen.availableGeometry() for screen in QGuiApplication.screens()]
        width, height = self.width(), self.height()
        rect = recovered_rect(state.x, state.y, width, height, screens)
        self.move(rect.topLeft())

    def current_state(self) -> WidgetState:
        return WidgetState(
            x=self.x(),
            y=self.y(),
            always_on_top=self.pin_button.isChecked(),
            visible=self.isVisible(),
            mode=self._mode,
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
        self._schedule_persist()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._initializing:
            self._persist_now()
            self.visibility_changed.emit(True)

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        if not self._initializing:
            self._persist_now()
            self.visibility_changed.emit(False)

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.hide()
