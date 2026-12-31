from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from devflow.domain.runs import Run, RunStatus
from devflow.presentation.components import divider, label, page, status_dot
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.profile_pages import ProfilePanel

_STATUS_COLUMN = 3


def _history_status_role(status: RunStatus) -> str:
    """Maps a *completed* run's status to a status_dot role - distinct
    from `components.run_status_role`, which also needs an in-progress
    run's live cancelling/error flags that a historical record doesn't
    carry. Same semantics as that function's own tail case: cancelled/
    interrupted reads as incomplete, not a failure."""
    if status is RunStatus.SUCCEEDED:
        return "success"
    if status is RunStatus.FAILED:
        return "alert"
    if status in (RunStatus.QUEUED, RunStatus.RUNNING):
        return "active"
    return "warning"


class HistoryPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        root, content = page("Run history")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)

        self.summary = label("Loading history…", role="muted")
        content.addWidget(self.summary)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ("Project / Environment", "Workflow", "Started", "Status", "Exit")
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setAccessibleName("Recent sync runs")
        content.addWidget(self.table, 1)
        content.addWidget(divider())
        self.details = label(role="muted", wrap=True)
        self.details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        content.addWidget(self.details)
        self._runs: list[Run] = []
        self.table.itemSelectionChanged.connect(self._show_details)

    def set_runs(self, runs: list[Run]) -> None:
        selected = (
            self._runs[self.table.currentRow()].id
            if self.table.currentRow() >= 0
            else None
        )
        self._runs = runs
        self.table.clearSelection()
        self.table.setRowCount(len(runs))
        self.details.clear()
        if runs:
            self.summary.setText(
                f"{len(runs)} recent {'run' if len(runs) == 1 else 'runs'}"
            )
        else:
            self.summary.setText("No runs yet. Start a sync from the dashboard.")
        for row, run in enumerate(runs):
            values = (
                f"{run.project_id} / {run.environment_id}",
                run.workflow_id,
                run.started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
                if run.started_at
                else "—",
                str(run.exit_code) if run.exit_code is not None else "—",
            )
            columns = (0, 1, 2, 4)  # Status (column 3) is a cell widget, not an item
            for column, value in zip(columns, values, strict=True):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)
            self.table.setCellWidget(
                row,
                _STATUS_COLUMN,
                status_dot(run.status.value.title(), _history_status_role(run.status)),
            )
            if run.id == selected:
                self.table.selectRow(row)

    def _show_details(self) -> None:
        row = self.table.currentRow()
        if not self.table.selectedItems() or not 0 <= row < len(self._runs):
            self.details.clear()
            return
        run = self._runs[row]
        queued = run.queued_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        completed = (
            run.completed_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            if run.completed_at
            else "—"
        )
        details = f"Queued {queued} · Completed {completed}"
        # Duration is derived purely from timestamps the row already
        # carries - a readability improvement, not a new data capability.
        if run.started_at and run.completed_at:
            seconds = int((run.completed_at - run.started_at).total_seconds())
            minutes, seconds = divmod(seconds, 60)
            duration = f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
            details += f" · Duration {duration}"
        if run.diagnostic:
            details += f"\n{run.diagnostic}"
        self.details.setText(details)


class SettingsPage(QWidget):
    reload_requested = Signal()

    def __init__(self, path: Path, profiles: ProfileController | None = None) -> None:
        super().__init__()
        root, content = page("Settings")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)

        content.addWidget(label("General", name="sectionTitle"))
        for title, value in (
            ("Application data directory", path.parent),
            ("Configuration file", path),
        ):
            field_label = label(title, role="muted")
            content.addWidget(field_label)
            setting = label(str(value), wrap=True)
            setting.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            content.addWidget(setting)
        self.result = label("Loading configuration…", wrap=True)
        self.result.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        content.addWidget(self.result)
        self.reload_button = QPushButton("Reload configuration")
        self.reload_button.clicked.connect(self.reload_requested.emit)
        content.addWidget(self.reload_button, alignment=Qt.AlignmentFlag.AlignLeft)
        if profiles is not None:
            content.addWidget(divider())
            content.addWidget(ProfilePanel(profiles))
        content.addStretch()
