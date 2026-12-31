from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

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


def status_dot(text: str = "", role: str = "") -> QWidget:
    """Stage N.1 reusable status indicator: a small colored "●" glyph
    (`QLabel#statusDot`, sized down in theme.py) next to a plain-text
    description - the macos-design-skill-aligned replacement for
    `status_pill`'s filled badge. The dot's role/color is purely an
    accelerator; `text_label` always carries the actual condition in
    words at normal (never muted-only) text color, so status is never
    communicated by color alone.

    Exposes `.dot` and `.text_label` so callers can inspect/test either
    part directly; `set_status_dot` below is the paired mutator, mirroring
    `status_pill`/`set_status_pill`'s existing calling convention.

    The outer widget is capped at `Maximum` horizontal size policy - a
    plain QWidget otherwise grows to fill whatever a parent QVBoxLayout
    column gives it (its default policy allows growth), and a surplus
    width then gets split roughly evenly between `dot` and `text_label`
    (both plain QLabels, both growable) by the internal QHBoxLayout -
    visually tearing the dot away from its text by however much surplus
    there is. `Maximum` keeps this widget hugging its natural content
    size, which is what a short "dot + a few words" indicator should
    always do regardless of how wide its container happens to be
    (Stage N.3: found via the remote section, whose status_dot sits
    below a long environment-name line that stretches the column wide).
    """
    widget = QWidget()
    widget.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    widget.dot = label("●", name="statusDot")
    widget.text_label = label(text)
    layout.addWidget(widget.dot, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(widget.text_label, 0, Qt.AlignmentFlag.AlignVCenter)
    widget.dot.setProperty("role", role)
    return widget


def set_status_dot(widget: QWidget, text: str, role: str = "") -> None:
    widget.text_label.setText(text)
    widget.dot.setProperty("role", role)
    widget.dot.style().unpolish(widget.dot)
    widget.dot.style().polish(widget.dot)
    # Stage N.4: found via the Dashboard's git-status line (a long string
    # replacing a short/empty one) rendering visibly clipped - the parent
    # layout's cached size hint for this Maximum-policy widget doesn't
    # always get invalidated by the text change alone within a single
    # event-loop pass. `updateGeometry()` forces that invalidation
    # immediately rather than relying on an incidental later pass to
    # catch it.
    widget.updateGeometry()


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
