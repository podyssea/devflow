from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFontDatabase, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from devflow.application.sync import ActiveRun
from devflow.domain.configuration import LaunchKind
from devflow.domain.remote import ConnectionState
from devflow.presentation.components import (
    connection_status,
    divider,
    label,
    page,
    run_status_role,
    set_status_dot,
    status_dot,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.icons import (
    branch_icon,
    database_icon,
    editor_icon,
    folder_icon,
    refresh_icon,
    terminal_icon,
)
from devflow.presentation.remote_controller import RemoteController
from devflow.presentation.theme import current_colors

LAUNCH_LABELS = {
    LaunchKind.PYCHARM: "PyCharm",
    LaunchKind.TABLEPLUS: "TablePlus",
    LaunchKind.FINDER: "Finder",
    LaunchKind.TERMINAL: "Terminal",
}

LAUNCH_ICONS = {
    LaunchKind.PYCHARM: editor_icon,
    LaunchKind.TABLEPLUS: database_icon,
    LaunchKind.FINDER: folder_icon,
    LaunchKind.TERMINAL: terminal_icon,
}


def _icon_color() -> str:
    app = QApplication.instance()
    return current_colors(app).text if app is not None else "#1D1D1F"


class _LaunchButton(QPushButton):
    """A tool-launcher control with an explicit, controlled icon-to-label
    gap. A plain QPushButton.setIcon()+setText() pairs the icon and text
    with a fixed, very tight style metric that QSS padding cannot adjust
    - confirmed directly (increasing padding only grows the button's
    outer margin, not the icon/text gap, in both a minimal reproduction
    and this app's own style). Giving the icon and label their own child
    QLabels inside a real QHBoxLayout makes the gap an explicit,
    deliberate value instead.

    Disabled-state icon fading (Qt's QIcon.Mode machinery) is reproduced
    manually here since a plain QLabel pixmap doesn't get that for free
    the way QPushButton.setIcon() does - `setEnabled` is overridden to
    keep the two in lockstep."""

    def __init__(self, text: str) -> None:
        super().__init__()
        inner = QHBoxLayout(self)
        inner.setContentsMargins(14, 7, 14, 7)
        inner.setSpacing(8)
        self.icon_label = QLabel()
        self.text_label = QLabel(text)
        inner.addWidget(self.icon_label)
        inner.addWidget(self.text_label)
        self._icon = QIcon()

    def set_icon_source(self, icon: QIcon) -> None:
        self._icon = icon
        self._refresh_pixmap()

    def _refresh_pixmap(self) -> None:
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        self.icon_label.setPixmap(self._icon.pixmap(16, 16, mode))

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self._refresh_pixmap()


class Dashboard(QWidget):
    project_selected = Signal(str)
    environment_selected = Signal(str)
    run_requested = Signal()
    cancel_requested = Signal()
    acknowledge_sync_requested = Signal(object)
    git_requested = Signal()
    launch_requested = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        root, content = page("Dashboard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(root)

        # Stage N.4 correction: five plain sections living directly on
        # the page background (no elevated card fills, no borders) -
        # separated by whitespace, a compact heading each, and a single
        # hairline divider between sections. `content`'s own spacing
        # (set by the shared `page()` helper) already provides a
        # consistent, modest inter-section gap; each section below uses
        # a *tighter* internal spacing for its own contents, which is
        # where the previous panel()-per-section design wasted most of
        # its vertical space (16px padding on all four sides, three
        # times over).

        # ---- 1. Client & environment context ------------------------
        client_section = QVBoxLayout()
        client_section.setSpacing(8)
        self.project = QComboBox()
        self.environment = QComboBox()
        selector_row = QHBoxLayout()
        for title, selector in (
            ("Project", self.project),
            ("Environment", self.environment),
        ):
            column = QVBoxLayout()
            field = label(title, role="muted")
            field.setBuddy(selector)
            selector.setAccessibleName(title)
            selector.setMinimumHeight(26)
            column.addWidget(field)
            column.addWidget(selector)
            selector_row.addLayout(column, 1)
        client_section.addLayout(selector_row)
        self.project_info = label("", role="muted", wrap=True)
        self.project_info.hide()
        client_section.addWidget(self.project_info)
        content.addLayout(client_section)
        content.addWidget(divider())

        # ---- 2. Git status & tool launchers --------------------------
        git_section = QVBoxLayout()
        git_section.setSpacing(8)
        git_header = QHBoxLayout()
        git_header.addWidget(label("Git & Tools", name="sectionTitle"))
        git_header.addStretch()
        # "Appropriately sized and discoverable": icon + visible text,
        # not a bare unlabeled icon easily mistaken for decoration.
        self.git_refresh = QToolButton()
        self.git_refresh.setObjectName("toolbarControl")
        self.git_refresh.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.git_refresh.setIcon(refresh_icon(_icon_color()))
        self.git_refresh.setText("Refresh")
        self.git_refresh.setToolTip("Refresh Git status")
        self.git_refresh.setAccessibleName("Refresh Git status")
        self.git_refresh.clicked.connect(self.git_requested.emit)
        git_header.addWidget(self.git_refresh)
        git_section.addLayout(git_header)

        branch_row = QHBoxLayout()
        branch_row.setSpacing(6)
        self.branch_icon_label = label()
        self.branch_icon_label.setPixmap(branch_icon(_icon_color()).pixmap(14, 14))
        self.git_branch = label("—")
        self.git_branch.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        branch_row.addWidget(self.branch_icon_label)
        branch_row.addWidget(self.git_branch)
        branch_row.addStretch()
        git_section.addLayout(branch_row)
        self.git_summary = status_dot("")
        git_section.addWidget(self.git_summary)

        launch_actions = QHBoxLayout()
        launch_actions.setSpacing(8)
        self.launch_buttons: dict[LaunchKind, QPushButton] = {}
        for kind, title in LAUNCH_LABELS.items():
            button = _LaunchButton(title)
            button.set_icon_source(LAUNCH_ICONS[kind](_icon_color()))
            button.clicked.connect(
                lambda _checked=False, kind=kind: self.launch_requested.emit(kind)
            )
            self.launch_buttons[kind] = button
            launch_actions.addWidget(button)
        git_section.addLayout(launch_actions)
        self.launch_notes = label("", role="muted", wrap=True)
        self.launch_notes.hide()
        git_section.addWidget(self.launch_notes)
        self.launch_feedback = label("", role="muted", wrap=True)
        self.launch_feedback.hide()
        git_section.addWidget(self.launch_feedback)
        content.addLayout(git_section)
        content.addWidget(divider())

        # ---- 3. Local synchronisation ---------------------------------
        sync_section = QVBoxLayout()
        sync_section.setSpacing(6)
        sync_section.addWidget(label("Local Synchronisation", name="sectionTitle"))
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.run_button = QPushButton("Run sync")
        self.run_button.setObjectName("primary")
        # Run and Cancel occupy the same visual slot - only one is ever
        # visible at a time (toggled in show_controls), matching the
        # accepted N.2 compact widget's single toggling sync button
        # rather than two buttons side by side. Both attributes stay
        # real, independent widgets (not merged into one), so existing
        # references to either keep working unchanged.
        self.cancel_button = QPushButton("Cancel sync")
        self.cancel_button.setObjectName("primary")
        self.cancel_button.hide()
        self.status = status_dot("Ready")
        self.status.setAccessibleName("Current run status")
        actions.addWidget(self.run_button)
        actions.addWidget(self.cancel_button)
        # The status dot sits directly beside the action button it
        # describes, in the same row, rather than on a separate line
        # below - keeping the two visually associated.
        actions.addWidget(self.status, 0, Qt.AlignmentFlag.AlignVCenter)
        actions.addStretch()
        sync_section.addLayout(actions)
        self.last_sync = label("Last sync: —", role="muted", wrap=True)
        sync_section.addWidget(self.last_sync)
        self.run_reason = label("", role="muted", wrap=True)
        self.run_reason.hide()
        sync_section.addWidget(self.run_reason)
        self.message = label("", role="alert", wrap=True)
        self.message.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.message.hide()
        sync_section.addWidget(self.message)
        # An uncertain outcome from a destructive sync (DevFlow itself
        # terminated the process, or it exited nonzero, after the
        # remote-affecting step may have already started) needs the same
        # explicit, reviewed acknowledgement a remote operation's unknown
        # outcome already does - hidden entirely unless one is pending.
        uncertain_row = QHBoxLayout()
        uncertain_row.setSpacing(10)
        self.uncertain_dot = status_dot("Uncertain outcome", "warning")
        self.uncertain_dot.hide()
        self.acknowledge_sync_button = QPushButton("Acknowledge…")
        self.acknowledge_sync_button.setObjectName("caution")
        self.acknowledge_sync_button.hide()
        uncertain_row.addWidget(self.uncertain_dot)
        uncertain_row.addWidget(self.acknowledge_sync_button)
        uncertain_row.addStretch()
        sync_section.addLayout(uncertain_row)
        self.uncertain_detail = label("", role="muted", wrap=True)
        self.uncertain_detail.hide()
        sync_section.addWidget(self.uncertain_detail)
        content.addLayout(sync_section)
        content.addWidget(divider())

        # ---- 4. Remote connection context -----------------------------
        # A short, bold status_dot (connection state) paired with a
        # separate, wrapping muted detail line (endpoint, service counts,
        # operation/error notes) under its own heading - same identity/
        # status split as the compact widget's own remote section,
        # instead of one long concatenated sentence with no label at
        # all. The whole section (heading, dot, detail, and the divider
        # that follows it) stays hidden together whenever no remote
        # target is selected - including permanently, for a profile with
        # no remote integration configured at all, since `show_remote`
        # is then simply never called.
        remote_section = QVBoxLayout()
        remote_section.setSpacing(6)
        self.remote_heading = label("Remote Connection", name="sectionTitle")
        remote_section.addWidget(self.remote_heading)
        self.remote_info = status_dot("")
        remote_section.addWidget(self.remote_info)
        self.remote_detail = label("", role="muted", wrap=True)
        remote_section.addWidget(self.remote_detail)
        content.addLayout(remote_section)
        self.remote_heading.hide()
        self.remote_info.hide()
        self.remote_detail.hide()
        self.remote_divider = divider()
        self.remote_divider.hide()
        content.addWidget(self.remote_divider)

        # ---- 5. Live output ---------------------------------------------
        output_header = QHBoxLayout()
        output_header.addWidget(label("Live Output", name="sectionTitle"))
        self.output_target = label("", role="muted")
        output_header.addWidget(self.output_target)
        output_header.addStretch()
        self.output_note = label("", role="muted")
        output_header.addWidget(self.output_note)
        content.addLayout(output_header)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setObjectName("console")
        self.output.setAccessibleName("Live execution output")
        self.output.setPlaceholderText("Output will appear when a sync starts.")
        self.output.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        # A generous floor so the console is never squeezed too small,
        # and the only stretch factor on the page - it absorbs all extra
        # height when the window grows, instead of the fixed-content
        # sections above it.
        self.output.setMinimumHeight(180)
        content.addWidget(self.output, 1)

        self._shown_run: str | None = None
        self._revision = -1
        self.project.currentIndexChanged.connect(self._project_selected)
        self.environment.currentIndexChanged.connect(self._environment_selected)
        self.run_button.clicked.connect(self.run_requested.emit)
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        self._pending_uncertain_run: object | None = None
        self.acknowledge_sync_button.clicked.connect(self._request_sync_acknowledgement)

        app = QApplication.instance()
        if app is not None:
            app.styleHints().colorSchemeChanged.connect(self._refresh_icon_colors)

    def _request_sync_acknowledgement(self) -> None:
        if self._pending_uncertain_run is not None:
            self.acknowledge_sync_requested.emit(self._pending_uncertain_run)

    def _refresh_icon_colors(self) -> None:
        """Git refresh, the branch glyph, and the four launcher icons are
        painted to fixed-color pixmaps/QIcons outside the stylesheet, so
        they do not repaint on their own when the system appearance flips
        - mirrors the compact widget's own `_refresh_icon_colors`."""
        color = _icon_color()
        self.git_refresh.setIcon(refresh_icon(color))
        self.branch_icon_label.setPixmap(branch_icon(color).pixmap(14, 14))
        for kind, button in self.launch_buttons.items():
            button.set_icon_source(LAUNCH_ICONS[kind](color))

    def _project_selected(self, index: int) -> None:
        if index >= 0:
            self.project_selected.emit(self.project.itemData(index))

    def _environment_selected(self, index: int) -> None:
        if index >= 0:
            self.environment_selected.emit(self.environment.itemData(index))

    def show_selection(self, controller: DesktopController) -> None:
        with QSignalBlocker(self.project), QSignalBlocker(self.environment):
            self.project.clear()
            self.environment.clear()
            if controller.config:
                for project in controller.config.projects:
                    self.project.addItem(project.name, project.id)
            if controller.project:
                self.project.setCurrentIndex(
                    self.project.findData(controller.project.id)
                )
                for environment in controller.project.environments:
                    self.environment.addItem(environment.name, environment.id)
            if controller.environment:
                self.environment.setCurrentIndex(
                    self.environment.findData(controller.environment.id)
                )
        self._show_project_info(controller)

    def _show_project_info(self, controller: DesktopController) -> None:
        project = controller.project
        environment = controller.environment
        lines: list[str] = []
        if project is not None:
            repository = project.git_directory or project.directory
            lines.append(
                f"Repository: {repository}"
                if repository
                else "Repository: Not configured for this client."
            )
        if environment is not None:
            remote_bits = []
            if environment.ssh:
                remote_bits.append(f"SSH {environment.ssh.hostname}")
            if environment.compose:
                remote_bits.append(
                    f"Compose project {environment.compose.project_name}"
                )
            lines.append(
                f"Environment: {environment.name} · {' · '.join(remote_bits)}"
                if remote_bits
                else f"Environment: {environment.name} · No remote configured"
            )
        self.project_info.setText("\n".join(lines))
        self.project_info.setVisible(bool(lines))

    def show_controls(self, controller: DesktopController) -> None:
        self.project.setEnabled(controller.can_select)
        self.environment.setEnabled(controller.can_select)
        self.run_button.setEnabled(controller.can_run)
        self.cancel_button.setEnabled(controller.can_cancel)
        self.run_button.setVisible(not controller.can_cancel)
        self.cancel_button.setVisible(controller.can_cancel)
        self.git_refresh.setEnabled(controller.can_select)
        run_status = controller.run.run.status if controller.run else None
        cancelling = bool(controller.run and controller.run.cancelling)
        role = run_status_role(controller.run_error, run_status, cancelling)
        set_status_dot(self.status, controller.run_status, role)
        outcome = controller.last_outcome
        self.last_sync.setText(
            f"Last sync: {outcome.value.title() if outcome else '—'}"
        )
        reason = controller.sync_reason
        self.run_button.setToolTip(reason)
        self.run_reason.setText(reason)
        self.run_reason.setVisible(bool(reason) and not controller.can_run)
        message = controller.message
        if not message and controller.run and not controller.run_error:
            message = controller.run.run.diagnostic or ""
        if not message and controller.sync.guard_error:
            # A resolved run's own guard record failed to clear - the run
            # itself is fine, but this target may now be wrongly blocked
            # until DevFlow restarts (see the implementation report).
            message = controller.sync.guard_error
        self.message.setText(message)
        self.message.setVisible(bool(message))
        pending = controller.pending_sync_acknowledgement()
        self._pending_uncertain_run = pending
        self.uncertain_dot.setVisible(pending is not None)
        self.acknowledge_sync_button.setVisible(pending is not None)
        self.uncertain_detail.setVisible(pending is not None)
        if pending is not None:
            self.uncertain_detail.setText(
                f"{pending.workflow_id} for {pending.project_id}/{pending.environment_id} "
                "did not reach a confirmed outcome. DevFlow cannot establish whether "
                "its remote effect completed - independently verify before "
                "acknowledging. New syncs for this client are blocked until then."
            )
        self.show_launch(controller)

    def show_git(self, controller: DesktopController) -> None:
        status = controller.git
        if status is None:
            self.git_branch.setText("—")
            set_status_dot(self.git_summary, controller.git_message, "muted")
            return
        self.git_branch.setText(status.branch or "Detached HEAD")
        if status.dirty:
            set_status_dot(
                self.git_summary,
                f"Dirty · {status.modified} modified · {status.staged} staged · "
                f"{status.untracked} untracked",
                "warning",
            )
        else:
            set_status_dot(self.git_summary, "Clean working tree", "success")

    def show_remote(self, remote: RemoteController) -> None:
        target = remote.target
        visible = target is not None
        self.remote_heading.setVisible(visible)
        self.remote_info.setVisible(visible)
        self.remote_detail.setVisible(visible)
        self.remote_divider.setVisible(visible)
        if target is None:
            return
        if remote.state is ConnectionState.CONNECTED and not target.compose:
            # No Compose project configured for this environment - there
            # is nothing to report container status on, which is not the
            # same thing as a failed status fetch (the branch below, via
            # freshness "Unavailable"), so this must not say "Status
            # unavailable".
            role, text = "success", "Connected"
        else:
            role, text = connection_status(
                remote.state, remote.service.freshness(target)
            )
        set_status_dot(self.remote_info, text, role)

        detail_parts = [target.endpoint]
        snapshot = remote.service.snapshots.get(target)
        if snapshot:
            running = len(
                {item.service for item in snapshot.instances if item.state == "running"}
            )
            detail_parts.append(f"{running}/{len(snapshot.services)} services running")
        if remote.service.active:
            detail_parts.append("Remote operation active")
        if remote.log and remote.log.buffer.parser.detected:
            error = remote.log.buffer.parser.detected[-1].exceptions[-1]
            detail_parts.append(f"Recent error: {error[:120]}")
        self.remote_detail.setText(" · ".join(detail_parts))

    def show_launch(self, controller: DesktopController) -> None:
        notes = []
        for kind, button in self.launch_buttons.items():
            available = controller.launch_available(kind)
            button.setEnabled(available)
            reason = controller.launch_reason(kind)
            button.setToolTip(reason)
            if reason and (not available or kind is LaunchKind.TABLEPLUS):
                notes.append(f"{LAUNCH_LABELS[kind]}: {reason}")
        self.launch_notes.setText(" · ".join(notes))
        self.launch_notes.setVisible(bool(notes))
        self.launch_feedback.setText(controller.launch_message)
        self.launch_feedback.setVisible(bool(controller.launch_message))
        self.launch_feedback.setProperty(
            "role", "alert" if controller.launch_error else "muted"
        )
        self.launch_feedback.style().unpolish(self.launch_feedback)
        self.launch_feedback.style().polish(self.launch_feedback)

    def show_run(self, handle: ActiveRun, target: str) -> None:
        if handle.run.id != self._shown_run:
            self._shown_run = handle.run.id
            self._revision = -1
            self.output.clear()
            self.output_note.clear()
            self.output_target.setText(target)
        if handle.output.revision != self._revision:
            scrollbar = self.output.verticalScrollBar()
            follow_tail = scrollbar.value() >= scrollbar.maximum()
            previous_scroll = scrollbar.value()
            self.output.setPlainText(handle.output.text())
            if follow_tail:
                self.output.moveCursor(QTextCursor.MoveOperation.End)
            else:
                scrollbar.setValue(previous_scroll)
            self.output_note.setText(
                "Showing latest output" if handle.output.truncated else ""
            )
            self._revision = handle.output.revision
