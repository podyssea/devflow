from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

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
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
    layout.setSpacing(SECTION_GAP)
    layout.addWidget(label(title, name="pageTitle"))
    return widget, layout


def panel() -> tuple[QFrame, QVBoxLayout]:
    widget = QFrame()
    widget.setProperty("panel", True)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(
        PANEL_PADDING, PANEL_PADDING, PANEL_PADDING, PANEL_PADDING
    )
    layout.setSpacing(12)
    return widget, layout
