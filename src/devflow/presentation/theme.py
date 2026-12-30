from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

PAGE_MARGIN = 28
SECTION_GAP = 20
PANEL_PADDING = 16


@dataclass(frozen=True)
class Colors:
    background: str
    sidebar: str
    panel: str
    text: str
    muted: str
    border: str
    selection: str
    accent: str
    accent_hover: str
    console: str
    console_text: str
    alert: str
    success: str
    warning: str


LIGHT = Colors(
    "#f8f9fb",
    "#eef1f5",
    "#ffffff",
    "#172234",
    "#506079",
    "#d4dce7",
    "#dbe8f9",
    "#2159ae",
    "#17488f",
    "#172234",
    "#e0e9fa",
    "#9d3a29",
    "#1d7a4c",
    "#9a6a12",
)
DARK = Colors(
    "#151a22",
    "#191f29",
    "#202834",
    "#eef2fa",
    "#a9b8cb",
    "#3c495d",
    "#2e4162",
    "#2a62b9",
    "#346fc6",
    "#10161e",
    "#dce7fa",
    "#ffae98",
    "#52b985",
    "#dba94a",
)


def current_colors(app: QApplication) -> Colors:
    """The palette `apply_theme` last chose for `app` - so other widgets
    (icons painted outside the stylesheet, such as a custom combo-box
    arrow) can track the same light/dark decision instead of hardcoding a
    color that never adapts when the system appearance changes."""
    return DARK if app.styleHints().colorScheme() == Qt.ColorScheme.Dark else LIGHT


def apply_theme(app: QApplication) -> None:
    colors = current_colors(app)
    # Dark backgrounds desaturate the shared `accent` enough that text set
    # directly in it (link-style buttons, with no border/fill to help
    # contrast; the "active"/in-progress status role) measures below
    # 4.5:1 against every dark surface it appears on - verified via the
    # WCAG relative-luminance formula, not eyeballed. Lighten just these
    # text uses in dark mode; `accent`/`accent_hover` themselves are left
    # untouched so primary-button branding is unaffected.
    dark_accent_text = "#82b3ee"
    dark_accent_text_hover = "#9ec4f1"
    link_color = dark_accent_text if colors is DARK else colors.accent
    link_hover = dark_accent_text_hover if colors is DARK else colors.accent_hover
    active_text = dark_accent_text if colors is DARK else colors.accent
    # The status pill's filled `selection` background is a new combination
    # this phase introduces - re-measuring against it (not assuming the
    # existing `success`/`warning` tokens still clear 4.5:1 just because
    # they're fine elsewhere) found they don't quite, in both themes.
    # Scoped to the pill alone; the plain `QLabel[role=...]` tokens used
    # everywhere else are untouched.
    pill_success = "#76c69e" if colors is DARK else "#166a40"
    pill_warning = colors.warning if colors is DARK else "#86590c"
    app.setStyleSheet(
        f"""
        QMainWindow, QWidget#workspace {{ background: {colors.background}; }}
        QScrollArea#pageScroll, QScrollArea#pageScroll > QWidget > QWidget {{
            background: transparent; border: 0;
        }}
        QFrame#sidebar {{ background: {colors.sidebar}; border-right: 1px solid {colors.border}; }}
        QFrame[panel="true"] {{
            background: {colors.panel}; border: 1px solid {colors.border}; border-radius: 9px;
        }}
        QLabel {{ color: {colors.text}; background: transparent; }}
        QLabel[role="muted"] {{ color: {colors.muted}; }}
        QLabel[role="alert"] {{ color: {colors.alert}; }}
        QLabel[role="success"] {{ color: {colors.success}; }}
        QLabel[role="warning"] {{ color: {colors.warning}; }}
        QLabel#pageTitle {{ font-size: 28px; font-weight: 650; }}
        QLabel#sectionTitle, QLabel#brand {{ font-size: 16px; font-weight: 650; }}
        QWidget#widgetSurface {{
            background: {colors.panel}; border: 1px solid {colors.border}; border-radius: 12px;
        }}
        QWidget#widgetHeader {{ background: transparent; }}
        QFrame#widgetDivider {{ background: {colors.border}; max-height: 1px; min-height: 1px; border: 0; }}
        QLabel#widgetBrand {{ font-size: 13px; font-weight: 800; }}
        QLabel#widgetSectionLabel {{
            font-size: 10px; font-weight: 700; letter-spacing: 1px; color: {colors.muted};
        }}
        QToolButton#chromeButton {{
            color: {colors.muted}; background: transparent; border: 1px solid transparent;
            border-radius: 6px; padding: 3px 7px;
        }}
        QToolButton#chromeButton:hover {{ background: {colors.background}; color: {colors.text}; }}
        QToolButton#chromeButton:checked {{
            background: {colors.selection}; color: {colors.accent}; border-color: {colors.selection};
        }}
        QLabel#status {{
            background: {colors.selection}; color: {colors.text};
            font-weight: 600; padding: 5px 10px; border-radius: 6px;
        }}
        QLabel#status[role="active"] {{ color: {active_text}; }}
        QLabel#status[role="success"] {{ color: {pill_success}; }}
        QLabel#status[role="warning"] {{ color: {pill_warning}; }}
        QLabel#status[role="alert"] {{ color: {colors.alert}; }}
        QLabel#status[role="muted"] {{ color: {colors.muted}; background: {colors.background}; }}
        QLabel#profileTag {{
            font-size: 10px; font-weight: 700; letter-spacing: 0.5px;
            padding: 1px 6px; border-radius: 4px; background: {colors.background};
            color: {colors.muted};
        }}
        QLabel#profileTag[role="success"] {{ color: {colors.success}; }}
        QLabel#profileTag[role="active"] {{ color: {active_text}; }}
        QLabel#profileTag[role="alert"] {{ color: {colors.alert}; }}
        QListWidget#navigation {{ background: transparent; border: 0; color: {colors.text}; }}
        QListWidget#navigation::item {{ padding: 9px 10px; border-radius: 6px; margin-bottom: 3px; }}
        QListWidget#navigation::item:selected {{
            background: {colors.selection}; color: {colors.text};
        }}
        QListWidget#navigation::item:hover:!selected {{ background: {colors.background}; }}
        QPushButton {{
            color: {colors.text}; background: {colors.panel};
            border: 1px solid {colors.border}; border-radius: 6px; padding: 6px 13px;
        }}
        QPushButton:hover:enabled {{ background: {colors.selection}; }}
        QPushButton#primary {{
            color: #ffffff; background: {colors.accent}; border-color: {colors.accent};
            font-weight: 600;
        }}
        QPushButton#primary:hover:enabled {{ background: {colors.accent_hover}; }}
        QPushButton:focus, QComboBox:focus {{ border: 2px solid {colors.accent}; }}
        QPushButton:disabled, QPushButton#primary:disabled {{
            color: {colors.muted}; background: {colors.background}; border-color: {colors.border};
        }}
        QLineEdit {{
            color: {colors.text}; background: {colors.panel}; border: 1px solid {colors.border};
            placeholder-text-color: {colors.muted}; border-radius: 6px; padding: 5px 8px;
        }}
        QLineEdit:focus {{ border-color: {colors.accent}; }}
        QComboBox {{
            color: {colors.text}; background: {colors.panel}; border: 1px solid {colors.border};
            border-radius: 6px; padding: 4px 8px;
        }}
        QComboBox:focus {{ border-color: {colors.accent}; }}
        QComboBox::drop-down {{
            subcontrol-origin: padding; subcontrol-position: top right;
            width: 22px; border: 0;
        }}
        QComboBox::drop-down:hover {{ background: {colors.selection}; }}
        QComboBox::down-arrow {{
            /* Zero-sized deliberately: the chevron itself is painted by
            _SearchableComboBox.paintEvent (reusing icons.chevron_icon),
            not drawn by the stylesheet - this just stops the style's
            default triangle from being drawn underneath it. */
            width: 0; height: 0; border: none;
        }}
        QComboBox QAbstractItemView {{
            background: {colors.panel}; color: {colors.text}; border: 1px solid {colors.border};
            selection-background-color: {colors.selection}; selection-color: {colors.text};
            outline: 0;
        }}
        QPushButton#compactButton {{ padding: 4px 8px; font-size: 11.5px; }}
        QPushButton#linkButton {{
            background: transparent; border: 0; color: {link_color};
            font-weight: 600; padding: 2px 4px;
        }}
        QPushButton#linkButton:hover:enabled {{ color: {link_hover}; }}
        QPushButton#linkButton:disabled {{ color: {colors.muted}; }}
        QPlainTextEdit#console {{
            color: {colors.console_text}; background: {colors.console};
            border: 0; border-radius: 6px; padding: 10px;
            selection-background-color: {colors.accent}; selection-color: #ffffff;
        }}
        QTableWidget {{
            background: {colors.panel}; alternate-background-color: {colors.background};
            color: {colors.text}; border: 0; selection-background-color: {colors.selection};
            selection-color: {colors.text};
        }}
        QHeaderView::section {{
            color: {colors.muted}; background: {colors.panel}; padding: 7px;
            border: 0; border-bottom: 1px solid {colors.border};
        }}
        """
    )
