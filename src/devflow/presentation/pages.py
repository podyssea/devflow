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

from devflow.domain.runs import Run
from devflow.presentation.components import label, page, panel
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.profile_pages import ProfilePanel


class HistoryPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        root, content = page("Run history")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)

        card, layout = panel()
        self.summary = label("Loading history…", role="muted")
        layout.addWidget(self.summary)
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
        layout.addWidget(self.table, 1)
        self.details = label(role="muted", wrap=True)
        self.details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.details)
        content.addWidget(card, 1)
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
                run.status.value.title(),
                str(run.exit_code) if run.exit_code is not None else "—",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)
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

        card, layout = panel()
        for title, value in (
            ("Application data directory", path.parent),
            ("Configuration file", path),
        ):
            layout.addWidget(label(title, name="sectionTitle"))
            setting = label(str(value), role="muted", wrap=True)
            setting.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            layout.addWidget(setting)
        self.result = label("Loading configuration…", wrap=True)
        self.result.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.result)
        self.reload_button = QPushButton("Reload configuration")
        self.reload_button.clicked.connect(self.reload_requested.emit)
        layout.addWidget(self.reload_button, alignment=Qt.AlignmentFlag.AlignLeft)
        content.addWidget(card)
        if profiles is not None:
            content.addWidget(ProfilePanel(profiles))
        content.addStretch()
