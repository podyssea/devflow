from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

# Graphite spacing/radius scale (graphite-kit/tokens.json: spacing, radius).
PAGE_MARGIN = 24
SECTION_GAP = 16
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


# macOS-native palette (Stage N.1) - the indigo accent and semantic status
# hues are retained unchanged from Graphite Design 2.0 per the approved
# direction ("indigo retained as the brand accent"); every neutral
# (background/sidebar/panel/elevated/border/text/muted) is revised toward
# Apple's own dark-gray/light-gray families - in particular the previous
# dark background (#0F1115) measured as visually indistinguishable from
# pure black, which the macos-design skill explicitly calls out as a
# mistake ("avoid pure black backgrounds - Apple uses dark grays").
# `selection` (an accent tint blended over the surface color) and
# `accent_hover` are still computed, not sourced from any spec, for the
# same reason as before. Every foreground/background pairing actually
# used in the stylesheet below is verified against the WCAG relative-
# luminance formula, not assumed - see the Stage N.1 verification output.
#
# Stage N.4: `sidebar` deepened in both themes (measured: the previous
# values sat at a 1.02-1.05 contrast ratio against `background` -
# essentially imperceptible as two distinct surfaces). Real macOS apps
# lean on vibrancy/translucency for this separation, which this app does
# not use (Stage N.3 investigated and the user rejected production
# vibrancy); a flat app needs a more deliberate color step to read as
# two regions instead of one. `text`/`muted` against the new `sidebar`
# were re-measured and still clear 4.5:1+ in both themes.
LIGHT = Colors(
    background="#F5F5F7",
    sidebar="#E7E7EA",
    panel="#FFFFFF",
    elevated="#EEEEF0",
    text="#1D1D1F",
    muted="#5E6066",
    border="#DCDCE0",
    selection="#EAE9F6",
    accent="#4F46B5",
    accent_hover="#433C9A",
    accent_text="#4338A0",
    console="#1C1C1E",
    console_text="#F5F5F7",
    alert="#B91C1C",
    success="#166534",
    warning="#854D0E",
    info="#1D4ED8",
)
DARK = Colors(
    background="#1C1C1E",
    sidebar="#141416",
    panel="#232325",
    elevated="#2C2C2E",
    text="#F5F5F7",
    muted="#98989D",
    border="#38383A",
    selection="#34364B",
    accent="#818CF8",
    accent_hover="#909AF9",
    accent_text="#A5B4FC",
    # Stage N.4 correction: this was identical to `background` (#1C1C1E)
    # - invisible as a distinct "terminal" surface once the Dashboard's
    # console lost its card border (removing that border is what this
    # correction pass explicitly asked for). Reused the same deepened
    # tone as `sidebar` - both read as "recessed" regions relative to
    # the main content background, verified at 16.9:1 against
    # `console_text` (was already fine in LIGHT, where console and
    # background were never the same color).
    console="#141416",
    console_text="#F5F5F7",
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
        QLabel {{ color: {colors.text}; background: transparent; }}
        QLabel[role="muted"] {{ color: {colors.muted}; }}
        QLabel[role="alert"] {{ color: {colors.alert}; }}
        QLabel[role="success"] {{ color: {colors.success}; }}
        QLabel[role="warning"] {{ color: {colors.warning}; }}
        QLabel[role="active"] {{ color: {colors.info}; }}
        QLabel#pageTitle {{ font-size: 19px; font-weight: 600; letter-spacing: -0.2px; }}
        QLabel#sectionTitle, QLabel#brand {{ font-size: 13px; font-weight: 600; }}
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
        /* Reusable borderless toolbar-style control (Stage N.1 foundation,
        wired into real widgets starting Stage N.2: the compact widget's
        header chrome - pin/collapse/open - and its tool launchers all use
        this one class now, replacing the former separate `chromeButton`
        and `launcherTile` rules). Transparent at rest, a soft highlight on
        hover/press, no permanent border - the macos-design skill calls
        out permanent control borders as something to avoid. Also serves
        icon+label tool-launcher buttons, hence the explicit font-size
        (harmless to the icon-only chrome buttons elsewhere, which never
        show text). */
        QToolButton#toolbarControl {{
            color: {colors.muted}; background: transparent; border: 1px solid transparent;
            border-radius: {RADIUS_SMALL}px; padding: 4px 8px; font-size: 11.5px;
        }}
        QToolButton#toolbarControl:hover:enabled {{ background: {colors.elevated}; color: {colors.text}; }}
        QToolButton#toolbarControl:pressed:enabled {{ background: {colors.selection}; }}
        QToolButton#toolbarControl:checked {{
            background: {colors.selection}; color: {colors.accent_text};
        }}
        /* Stage N.1 shipped this as `color: colors.border` - correct for
        a hairline separator, but that same token measures ~1.3:1 against
        every surface (intentionally, separators aren't meant to be read),
        so a disabled toolbarControl using it was effectively invisible
        rather than legibly disabled. Found wiring the first real
        disabled toolbarControl (tool launchers) in Stage N.2; `muted`
        clears 4.5:1+ against every surface in both themes (see Stage
        N.1's contrast measurements). */
        QToolButton#toolbarControl:disabled {{ color: {colors.muted}; }}
        QToolButton#toolbarControl:focus {{ border: 2px solid {colors.accent}; }}
        /* The small "●" glyph used by `components.status_dot` - sized
        down from the default label font so it reads as a dot, not a
        bullet point; color comes from the existing `role` system
        (QLabel[role=...] below), so no new color rule is needed. */
        QLabel#statusDot {{ font-size: 9px; }}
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
        /* Stage N.5: destructive actions (data loss - e.g. removing
        Compose volumes) and unknown-outcome acknowledgements must read
        as visually distinct from an ordinary action, not just be gated
        behind a confirmation dialog - text/border tint only, never the
        sole signal (the button's own label already states the action in
        words). */
        QPushButton#danger {{ color: {colors.alert}; border-color: {colors.alert}; }}
        QPushButton#danger:hover:enabled {{ background: {colors.alert}; color: {colors.background}; }}
        QPushButton#caution {{ color: {colors.warning}; border-color: {colors.warning}; }}
        QPushButton#caution:hover:enabled {{ background: {colors.warning}; color: {colors.background}; }}
        QPushButton#danger:disabled, QPushButton#caution:disabled {{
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
        /* Stage N.4: a thin, subtle, native-inspired scrollbar - the
        unstyled Qt default renders as a chunky, non-native-looking
        scrollbar once an app-wide QSS stylesheet is in effect (which
        overrides the platform style's own rendering). Not real macOS
        auto-hiding overlay scrollbars (that needs native AppKit
        bridging, out of scope - see the Stage N.3 vibrancy
        investigation for why that bridge isn't used here), but thin,
        borderless, and unobtrusive, same spirit. */
        QScrollBar:vertical {{
            background: transparent; width: 10px; margin: 2px 2px 2px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {colors.border}; border-radius: 4px; min-height: 24px;
        }}
        QScrollBar::handle:vertical:hover {{ background: {colors.muted}; }}
        QScrollBar:horizontal {{
            background: transparent; height: 10px; margin: 0 2px 2px 2px;
        }}
        QScrollBar::handle:horizontal {{
            background: {colors.border}; border-radius: 4px; min-width: 24px;
        }}
        QScrollBar::handle:horizontal:hover {{ background: {colors.muted}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{
            height: 0; width: 0; border: none; background: none;
        }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
        """
    )
