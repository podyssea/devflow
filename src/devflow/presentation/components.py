from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from devflow.domain.remote import ConnectionState
from devflow.domain.runs import RunStatus
from devflow.presentation.theme import PAGE_MARGIN, PANEL_PADDING, SECTION_GAP


def label(
    text: str = "", *, role: str = "", name: str = "", wrap: bool = False
) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    widget.setObjectName(name)
    if role:
        widget.setProperty("role", role)
    return widget


def page(title: str) -> tuple[QWidget, QVBoxLayout]:
    inner = QWidget()
    layout = QVBoxLayout(inner)
    layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
    layout.setSpacing(SECTION_GAP)
    layout.addWidget(label(title, name="pageTitle"))

    scroll = QScrollArea()
    scroll.setObjectName("pageScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(inner)
    return scroll, layout


def panel() -> tuple[QFrame, QVBoxLayout]:
    widget = QFrame()
    widget.setProperty("panel", True)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(
        PANEL_PADDING, PANEL_PADDING, PANEL_PADDING, PANEL_PADDING
    )
    layout.setSpacing(12)
    return widget, layout


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("widgetDivider")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


def status_pill(text: str = "", role: str = "") -> QLabel:
    """A small, filled status indicator shared by every page that shows a
    live operational state (sync/run status, SSH connection, log
    streaming) - `role` drives its color (`QLabel#status[role=...]` in
    theme.py), but the text itself always states the condition in words,
    so state is never communicated by color alone."""
    widget = label(text, name="status")
    widget.setProperty("role", role)
    return widget


def set_status_pill(widget: QLabel, text: str, role: str = "") -> None:
    widget.setText(text)
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def run_status_role(
    run_error: bool, run_status: RunStatus | None, cancelling: bool
) -> str:
    """Maps an in-progress or finished run to a `status_pill` role. Pure
    presentation logic reading state `DesktopController`/`CompactWidget`
    already expose - adds no new controller state."""
    if run_error:
        return "alert"
    if run_status is None:
        return ""
    if cancelling:
        return "warning"
    if run_status in (RunStatus.QUEUED, RunStatus.RUNNING):
        return "active"
    if run_status is RunStatus.SUCCEEDED:
        return "success"
    if run_status is RunStatus.FAILED:
        return "alert"
    return "warning"  # CANCELLED, INTERRUPTED: incomplete, not a failure


def connection_status(state: ConnectionState, freshness: str | None) -> tuple[str, str]:
    """Maps SSH connection state + Compose status freshness to a
    `status_pill` (role, text) pair shared by Containers and Logs - a
    `CONNECTED` SSH session with stale or unavailable container status is
    deliberately never shown as "success", so the pill never implies a
    remote environment is healthy on connection state alone."""
    if state is ConnectionState.DISCONNECTED:
        return "alert", "Disconnected"
    if state is ConnectionState.CONNECTING:
        return "active", "Connecting…"
    if freshness == "Current":
        return "success", "Connected"
    if freshness == "Stale":
        return "warning", "Connected · Stale"
    return "warning", "Connected · Status unavailable"
