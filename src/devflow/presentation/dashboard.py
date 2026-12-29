from PySide6.QtCore import Qt, Signal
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
from devflow.domain.configuration import Configuration, Project
from devflow.presentation.components import label, page, panel


class Dashboard(QWidget):
    run_requested = Signal()
    cancel_requested = Signal()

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
            column.addWidget(field)
            column.addWidget(selector)
            row.addLayout(column, 1)
        target_layout.addLayout(row)

        actions = QHBoxLayout()
        self.run_button = QPushButton("Run sync")
        self.run_button.setObjectName("primary")
        self.cancel_button = QPushButton("Cancel")
        self.status = label("Ready", name="status")
        self.status.setAccessibleName("Current run status")
        actions.addWidget(self.run_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        actions.addWidget(self.status)
        target_layout.addLayout(actions)

        self.message = label("", role="alert", wrap=True)
        self.message.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.message.hide()
        target_layout.addWidget(self.message)
        content.addWidget(target)

        console, console_layout = panel()
        header = QHBoxLayout()
        header.addWidget(label("Live output", name="sectionTitle"))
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

        self._projects: tuple[Project, ...] = ()
        self._configured = False
        self._busy = False
        self._revision = -1
        self.project.currentIndexChanged.connect(self._select_project)
        self.run_button.clicked.connect(self.run_requested.emit)
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        self._update_controls()

    def configure(self, config: Configuration | None) -> None:
        project_id = self.project.currentData()
        environment_id = self.environment.currentData()
        self._projects = config.projects if config else ()
        self.project.blockSignals(True)
        self.project.clear()
        for project in self._projects:
            self.project.addItem(project.name, project.id)
        index = self.project.findData(project_id)
        self.project.setCurrentIndex(max(0, index))
        self.project.blockSignals(False)
        self._select_project(self.project.currentIndex())
        index = self.environment.findData(environment_id)
        if index >= 0:
            self.environment.setCurrentIndex(index)
        self._configured = bool(self._projects)
        self._update_controls()

    def _select_project(self, index: int) -> None:
        self.environment.clear()
        if index >= 0:
            for environment in self._projects[index].environments:
                self.environment.addItem(environment.name, environment.id)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_controls()

    def _update_controls(self) -> None:
        can_run = self._configured and not self._busy
        self.project.setEnabled(can_run)
        self.environment.setEnabled(can_run)
        self.run_button.setEnabled(can_run)
        self.cancel_button.setEnabled(self._busy)

    def set_message(self, message: str) -> None:
        self.message.setText(message)
        self.message.setVisible(bool(message))

    def reset_output(self) -> None:
        self.output.clear()
        self.output_note.clear()
        self._revision = -1

    def show_run(self, handle: ActiveRun) -> None:
        run = handle.run
        self.status.setText(
            "Cancelling…" if handle.cancelling else run.status.value.title()
        )
        if handle.cancelling:
            self.cancel_button.setEnabled(False)
        if run.diagnostic:
            self.set_message(run.diagnostic)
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
