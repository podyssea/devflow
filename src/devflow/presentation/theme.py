from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

# Graphite spacing/radius scale (graphite-kit/tokens.json: spacing, radius).
PAGE_MARGIN = 24
SECTION_GAP = 16
PANEL_PADDING = 16
RADIUS_SMALL = 6
RADIUS_MEDIUM = 8
RADIUS_LARGE = 12


@dataclass(frozen=True)
class Colors:
    background: str
    sidebar: str
    panel: str
    elevated: str
    text: str
    muted: str
    border: str
    selection: str
    accent: str
    accent_hover: str
    accent_text: str
    console: str
    console_text: str
    alert: str
    success: str
    warning: str
    info: str


# Graphite Design 2.0 palette (graphite-kit/tokens.json), with two values
# the token file deliberately leaves to implementation: `selection` (a
# low-alpha accent tint over `panel`/`elevated`, computed rather than
# invented, so hover/selected states read as "accent-tinted" consistent
# with the reference) and `accent_hover` (accent shifted toward white in
# dark mode, toward black in light mode). Every other value is copied
# directly from tokens.json without adjustment. Contrast for every
# foreground/background pairing actually used below is verified in
# `deliverables/graphite-v2-prototype-1.zip`'s contrast-ratios.txt, not
# assumed from the source palette alone.
LIGHT = Colors(
    background="#F5F6F8",
    sidebar="#E9EBF1",
    panel="#FFFFFF",
    elevated="#E9EBF1",
    text="#171A22",
    muted="#50596B",
    border="#C9CED8",
    selection="#EAE9F6",
    accent="#4F46B5",
    accent_hover="#433C9A",
    accent_text="#4338A0",
    console="#0F1115",
    console_text="#F1F2F4",
    alert="#B91C1C",
    success="#166534",
    warning="#854D0E",
    info="#1D4ED8",
)
DARK = Colors(
    background="#0F1115",
    sidebar="#252A32",
    panel="#1A1D23",
    elevated="#252A32",
    text="#F1F2F4",
    muted="#969BA6",
    border="#2F3540",
    selection="#2A2F45",
    accent="#818CF8",
    accent_hover="#909AF9",
    accent_text="#A5B4FC",
    console="#0F1115",
    console_text="#F1F2F4",
    alert="#F87171",
    success="#4ADE80",
    warning="#FBBF24",
    info="#60A5FA",
)


def current_colors(app: QApplication) -> Colors:
    """The palette `apply_theme` last chose for `app` - so other widgets
    (icons painted outside the stylesheet, such as a custom combo-box
    arrow or the header mark) can track the same light/dark decision
    instead of hardcoding a color that never adapts when the system
    appearance changes."""
    return DARK if app.styleHints().colorScheme() == Qt.ColorScheme.Dark else LIGHT


def apply_theme(app: QApplication) -> None:
    colors = current_colors(app)
    # Graphite spec: "dark primary button use dark text on light indigo or
    # a darker indigo fill with white text, verified." Measured both
    # options against each theme's actual `accent` value rather than
    # assuming one convention fits both: white-on-DARK.accent is 2.98:1
    # (fails normal-text 4.5:1); DARK.background-on-DARK.accent is 6.33:1
    # (passes). White-on-LIGHT.accent is 7.30:1 (passes). So the primary
    # button's text color is genuinely theme-conditional, not a constant.
    primary_text = colors.background if colors is DARK else "#FFFFFF"
    app.setStyleSheet(
        f"""
        QMainWindow, QWidget#workspace {{ background: {colors.background}; }}
        QScrollArea#pageScroll, QScrollArea#pageScroll > QWidget > QWidget {{
            background: transparent; border: 0;
        }}
        QFrame#sidebar {{ background: {colors.sidebar}; border-right: 1px solid {colors.border}; }}
        QFrame[panel="true"] {{
            background: {colors.panel}; border: 1px solid {colors.border};
            border-radius: {RADIUS_LARGE}px;
        }}
        QLabel {{ color: {colors.text}; background: transparent; }}
        QLabel[role="muted"] {{ color: {colors.muted}; }}
        QLabel[role="alert"] {{ color: {colors.alert}; }}
        QLabel[role="success"] {{ color: {colors.success}; }}
        QLabel[role="warning"] {{ color: {colors.warning}; }}
        QLabel[role="active"] {{ color: {colors.info}; }}
        QLabel#pageTitle {{ font-size: 28px; font-weight: 650; }}
        QLabel#sectionTitle, QLabel#brand {{ font-size: 16px; font-weight: 650; }}
        /* `#compactWidgetWindow` (the real top-level/native window) is
        deliberately left unstyled here: Qt does not paint a QSS
        `background` on the same widget that has WA_TranslucentBackground
        set - verified directly (a minimal reproduction with both on one
        widget renders fully transparent everywhere, not just the
        corners). `#widgetSurface`, a plain child filling the window with
        zero margin, owns the single rounded background/border instead;
        painting on a *child* widget is unaffected by the top-level's own
        translucency, and the top-level's genuinely transparent canvas is
        exactly what shows through the four corners this rounds away -
        real desktop transparency, not a mismatched opaque fill. */
        QWidget#widgetSurface {{
            background: {colors.panel}; border: 1px solid {colors.border};
            border-radius: {RADIUS_LARGE}px;
        }}
        QWidget#widgetHeader {{ background: transparent; }}
        QFrame#widgetDivider {{ background: {colors.border}; max-height: 1px; min-height: 1px; border: 0; }}
        QLabel#widgetBrand {{ font-size: 14px; font-weight: 650; }}
        QLabel#widgetSectionLabel {{
            font-size: 10px; font-weight: 700; letter-spacing: 1px; color: {colors.muted};
        }}
        QToolButton#chromeButton {{
            color: {colors.muted}; background: transparent; border: 1px solid transparent;
            border-radius: {RADIUS_SMALL}px; padding: 3px 7px;
        }}
        QToolButton#chromeButton:hover {{ background: {colors.elevated}; color: {colors.text}; }}
        QToolButton#chromeButton:pressed {{ background: {colors.selection}; }}
        QToolButton#chromeButton:checked {{
            background: {colors.selection}; color: {colors.accent_text}; border-color: {colors.selection};
        }}
        QToolButton#launcherTile {{
            color: {colors.text}; background: {colors.elevated};
            border: 1px solid {colors.border}; border-radius: {RADIUS_MEDIUM}px;
            padding: 6px 2px; font-size: 11px;
        }}
        QToolButton#launcherTile:hover:enabled {{ background: {colors.selection}; border-color: {colors.accent}; }}
        QToolButton#launcherTile:pressed:enabled {{ background: {colors.selection}; }}
        QToolButton#launcherTile:disabled {{ color: {colors.muted}; background: {colors.background}; }}
        QLabel#status {{
            background: {colors.elevated}; color: {colors.text};
            font-weight: 600; padding: 5px 10px; border-radius: {RADIUS_SMALL}px;
        }}
        QLabel#status[role="active"] {{ color: {colors.info}; }}
        QLabel#status[role="success"] {{ color: {colors.success}; }}
        QLabel#status[role="warning"] {{ color: {colors.warning}; }}
        QLabel#status[role="alert"] {{ color: {colors.alert}; }}
        QLabel#status[role="muted"] {{ color: {colors.muted}; background: {colors.background}; }}
        QLabel#profileTag {{
            font-size: 10px; font-weight: 700; letter-spacing: 0.5px;
            padding: 1px 6px; border-radius: 4px; background: {colors.background};
            color: {colors.muted};
        }}
        QLabel#profileTag[role="success"] {{ color: {colors.success}; }}
        QLabel#profileTag[role="active"] {{ color: {colors.info}; }}
        QLabel#profileTag[role="alert"] {{ color: {colors.alert}; }}
        QListWidget#navigation {{ background: transparent; border: 0; color: {colors.text}; }}
        QListWidget#navigation::item {{ padding: 9px 10px; border-radius: {RADIUS_SMALL}px; margin-bottom: 3px; }}
        QListWidget#navigation::item:selected {{
            background: {colors.selection}; color: {colors.text};
        }}
        QListWidget#navigation::item:hover:!selected {{ background: {colors.background}; }}
        QPushButton {{
            color: {colors.text}; background: {colors.panel};
            border: 1px solid {colors.border}; border-radius: {RADIUS_MEDIUM}px; padding: 6px 13px;
        }}
        QPushButton:hover:enabled {{ background: {colors.selection}; }}
        QPushButton:pressed:enabled {{ background: {colors.elevated}; }}
        QPushButton#primary {{
            color: {primary_text}; background: {colors.accent}; border-color: {colors.accent};
            font-weight: 600;
        }}
        QPushButton#primary:hover:enabled {{ background: {colors.accent_hover}; border-color: {colors.accent_hover}; }}
        QPushButton#primary:pressed:enabled {{ background: {colors.accent_hover}; }}
        QPushButton:focus, QComboBox:focus {{ border: 2px solid {colors.accent}; }}
        QPushButton:disabled, QPushButton#primary:disabled {{
            color: {colors.muted}; background: {colors.background}; border-color: {colors.border};
        }}
        QLineEdit {{
            color: {colors.text}; background: {colors.panel}; border: 1px solid {colors.border};
            placeholder-text-color: {colors.muted}; border-radius: {RADIUS_MEDIUM}px; padding: 5px 8px;
        }}
        QLineEdit:focus {{ border-color: {colors.accent}; }}
        QComboBox {{
            color: {colors.text}; background: {colors.panel}; border: 1px solid {colors.border};
            border-radius: {RADIUS_MEDIUM}px; padding: 4px 8px;
        }}
        QComboBox:hover {{ border-color: {colors.accent}; }}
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
            background: transparent; border: 0; color: {colors.accent_text};
            font-weight: 600; padding: 2px 4px;
        }}
        QPushButton#linkButton:hover:enabled {{ color: {colors.accent_hover}; }}
        QPushButton#linkButton:disabled {{ color: {colors.muted}; }}
        QPlainTextEdit#console {{
            color: {colors.console_text}; background: {colors.console};
            border: 0; border-radius: {RADIUS_MEDIUM}px; padding: 10px;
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
