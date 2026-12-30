from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from devflow.application.sync import ActiveRun
from devflow.domain.configuration import LaunchKind
from devflow.presentation.components import (
    label,
    page,
    panel,
    run_status_role,
    set_status_pill,
    status_pill,
)
from devflow.presentation.controller import DesktopController
from devflow.presentation.remote_controller import RemoteController

LAUNCH_LABELS = {
    LaunchKind.PYCHARM: "PyCharm",
    LaunchKind.TABLEPLUS: "TablePlus",
    LaunchKind.FINDER: "Finder",
    LaunchKind.TERMINAL: "Terminal",
}


class Dashboard(QWidget):
    project_selected = Signal(str)
    environment_selected = Signal(str)
    run_requested = Signal()
    cancel_requested = Signal()
    git_requested = Signal()
    launch_requested = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        root, content = page("Dashboard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(root)

        target, target_layout = panel()
        target_layout.addWidget(label("Local synchronisation", name="sectionTitle"))
        self.project = QComboBox()
        self.environment = QComboBox()
        row = QHBoxLayout()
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
            row.addLayout(column, 1)
        target_layout.addLayout(row)

        self.project_info = label("", role="muted", wrap=True)
        self.project_info.hide()
        target_layout.addWidget(self.project_info)

        actions = QHBoxLayout()
        self.run_button = QPushButton("Run sync")
        self.run_button.setObjectName("primary")
        self.cancel_button = QPushButton("Cancel sync")
        actions.addWidget(self.run_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        target_layout.addLayout(actions)

        status_row = QHBoxLayout()
        self.last_sync = label("Last sync: —", role="muted", wrap=True)
        self.status = status_pill("Ready")
        self.status.setAccessibleName("Current run status")
        status_row.addWidget(self.last_sync, 1)
        status_row.addWidget(self.status)
        target_layout.addLayout(status_row)

        self.run_reason = label("", role="muted", wrap=True)
        self.run_reason.hide()
        target_layout.addWidget(self.run_reason)

        self.message = label("", role="alert", wrap=True)
        self.message.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.message.hide()
        target_layout.addWidget(self.message)
        content.addWidget(target)

        tools, tools_layout = panel()
        git_header = QHBoxLayout()
        git_header.addWidget(label("Git status", name="sectionTitle"))
        git_header.addStretch()
        self.git_refresh = QPushButton("Refresh")
        self.git_refresh.setAccessibleName("Refresh Git status")
        self.git_refresh.clicked.connect(self.git_requested.emit)
        git_header.addWidget(self.git_refresh)
        tools_layout.addLayout(git_header)
        self.git_branch = label("—")
        self.git_branch.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.git_summary = label("", role="muted", wrap=True)
        tools_layout.addWidget(self.git_branch)
        tools_layout.addWidget(self.git_summary)

        tools_layout.addWidget(label("Open in", name="sectionTitle"))
        launch_actions = QHBoxLayout()
        launch_actions.setSpacing(8)
        self.launch_buttons: dict[LaunchKind, QPushButton] = {}
        for kind, title in LAUNCH_LABELS.items():
            button = QPushButton(title)
            button.clicked.connect(
                lambda _checked=False, kind=kind: self.launch_requested.emit(kind)
            )
            self.launch_buttons[kind] = button
            launch_actions.addWidget(button)
        tools_layout.addLayout(launch_actions)
        self.launch_notes = label("", role="muted", wrap=True)
        self.launch_notes.hide()
        tools_layout.addWidget(self.launch_notes)
        self.launch_feedback = label("", role="muted", wrap=True)
        self.launch_feedback.hide()
        tools_layout.addWidget(self.launch_feedback)
        content.addWidget(tools)
        self.remote_info = label("", role="muted", wrap=True)
        self.remote_info.hide()
        content.addWidget(self.remote_info)

        console, console_layout = panel()
        header = QHBoxLayout()
        header.addWidget(label("Live output", name="sectionTitle"))
        self.output_target = label("", role="muted")
        header.addWidget(self.output_target)
        header.addStretch()
        self.output_note = label("", role="muted")
        header.addWidget(self.output_note)
        console_layout.addLayout(header)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setObjectName("console")
        self.output.setAccessibleName("Live execution output")
        self.output.setPlaceholderText("Output will appear when a sync starts.")
        self.output.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        console_layout.addWidget(self.output)
        content.addWidget(console, 1)

        self._shown_run: str | None = None
        self._revision = -1
        self.project.currentIndexChanged.connect(self._project_selected)
        self.environment.currentIndexChanged.connect(self._environment_selected)
        self.run_button.clicked.connect(self.run_requested.emit)
        self.cancel_button.clicked.connect(self.cancel_requested.emit)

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
        self.git_refresh.setEnabled(controller.can_select)
        run_status = controller.run.run.status if controller.run else None
        cancelling = bool(controller.run and controller.run.cancelling)
        role = run_status_role(controller.run_error, run_status, cancelling)
        set_status_pill(self.status, controller.run_status, role)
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
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.show_launch(controller)

    def show_git(self, controller: DesktopController) -> None:
        status = controller.git
        if status is None:
            self.git_branch.setText("—")
            self.git_summary.setText(controller.git_message)
            return
        self.git_branch.setText(status.branch or "Detached HEAD")
        if status.dirty:
            self.git_summary.setText(
                f"Dirty · {status.modified} modified · {status.staged} staged · "
                f"{status.untracked} untracked"
            )
        else:
            self.git_summary.setText("Clean working tree")

    def show_remote(self, remote: RemoteController) -> None:
        target = remote.target
        self.remote_info.setVisible(target is not None)
        if target is None:
            return
        snapshot = remote.service.snapshots.get(target)
        text = f"SSH {remote.state.value.lower()} · {target.endpoint}"
        if snapshot:
            running = len(
                {item.service for item in snapshot.instances if item.state == "running"}
            )
            text += f" · {running}/{len(snapshot.services)} services running ({remote.service.freshness(target).lower()})"
        elif target.compose:
            text += " · Container status unavailable"
        if remote.service.active:
            text += " · Remote operation active"
        if remote.log and remote.log.buffer.parser.detected:
            error = remote.log.buffer.parser.detected[-1].exceptions[-1]
            text += f" · Recent error: {error[:120]}"
        self.remote_info.setText(text)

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
