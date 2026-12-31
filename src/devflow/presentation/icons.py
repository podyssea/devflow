import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_ASSETS = Path(__file__).parent / "assets"


def _mark_layers(scale: float) -> list[QPainterPath]:
    """The Graphite layered-mark geometry (graphite-kit/assets/mark-*.svg,
    128x128 viewBox) scaled to an arbitrary logical size - a newly drawn
    vector interpretation of the supplied asset's path data, not a traced
    copy, so it renders crisply at any icon size without needing QtSvg at
    paint time."""

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * scale, y * scale)

    top = QPainterPath()
    top.moveTo(pt(16, 38))
    top.lineTo(pt(64, 12))
    top.lineTo(pt(112, 38))
    top.lineTo(pt(64, 64))
    top.closeSubpath()

    middle = QPainterPath()
    middle.moveTo(pt(16, 57))
    middle.lineTo(pt(64, 83))
    middle.lineTo(pt(112, 57))
    middle.lineTo(pt(112, 68))
    middle.lineTo(pt(64, 94))
    middle.lineTo(pt(16, 68))
    middle.closeSubpath()

    bottom = QPainterPath()
    bottom.moveTo(pt(16, 77))
    bottom.lineTo(pt(64, 103))
    bottom.lineTo(pt(112, 77))
    bottom.lineTo(pt(112, 88))
    bottom.lineTo(pt(64, 114))
    bottom.lineTo(pt(16, 88))
    bottom.closeSubpath()

    return [top, middle, bottom]


def mark_icon(color: str, *, size: int = 16) -> QIcon:
    """The DevFlow application mark (graphite-kit's layered-geometric
    logo) as a single-color flat icon, for contexts that need it inline
    with text - the compact widget's header brand, in particular.
    `size` is the LOGICAL icon size; `_canvas` takes a physical pixel
    count before its own devicePixelRatio(2), hence `size * 2`."""
    pixmap, painter = _canvas(size * 2)
    with painter:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        for layer in _mark_layers(size / 128):
            painter.drawPath(layer)
    return QIcon(pixmap)


def menu_bar_icon() -> QIcon:
    pixmap = QPixmap(36, 36)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#000000"))
        for layer in _mark_layers(18 / 128):
            painter.drawPath(layer)
    icon = QIcon(pixmap)
    icon.setIsMask(True)
    return icon


def app_icon() -> QIcon:
    """The packaged Graphite application icon (graphite-kit/assets/
    app-icon-1024.png, copied into presentation/assets at build time) -
    used for `QApplication.setWindowIcon()`. No .app bundle/Info.plist
    exists yet (Phase 5 packaging is still future work), so this affects
    the Dock icon only while the process is running, not a persistently
    installed icon - see the prototype report for this limitation."""
    return QIcon(str(_ASSETS / "app-icon.png"))


def _canvas(size: int = 32) -> tuple[QPixmap, QPainter]:
    pixmap = QPixmap(size, size)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    return pixmap, painter


def pin_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(6, 4, 8, 8))
        painter.drawLine(QPointF(10, 11), QPointF(10, 16))
        painter.drawLine(QPointF(7, 16), QPointF(13, 16))
    return QIcon(pixmap)


def chevron_icon(color: str, *, up: bool) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        if up:
            path.moveTo(5, 12)
            path.lineTo(10, 7)
            path.lineTo(15, 12)
        else:
            path.moveTo(5, 8)
            path.lineTo(10, 13)
            path.lineTo(15, 8)
        painter.drawPath(path)
    return QIcon(pixmap)


def expand_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        # Two opposite-corner arrows, like a "maximize" glyph.
        top = QPainterPath()
        top.moveTo(8, 4)
        top.lineTo(13, 4)
        top.lineTo(13, 9)
        top.moveTo(13, 4)
        top.lineTo(7, 10)
        painter.drawPath(top)
        bottom = QPainterPath()
        bottom.moveTo(12, 16)
        bottom.lineTo(7, 16)
        bottom.lineTo(7, 11)
        bottom.moveTo(7, 16)
        bottom.lineTo(13, 10)
        painter.drawPath(bottom)
    return QIcon(pixmap)


def refresh_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(3, 3, 13, 13), 40 * 16, 260 * 16)
        arrow = QPainterPath()
        arrow.moveTo(14.5, 4.5)
        arrow.lineTo(16, 7)
        arrow.lineTo(13, 7.3)
        painter.fillPath(arrow, QColor(color))
    return QIcon(pixmap)


def branch_icon(color: str) -> QIcon:
    """A generic Git-branch glyph (two nodes and a fork), not any
    third-party VCS brand mark."""
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(5.5, 4.5), QPointF(5.5, 13.5))
        path = QPainterPath()
        path.moveTo(5.5, 7.5)
        path.cubicTo(5.5, 10.5, 11.5, 9, 11.5, 6.5)
        painter.drawPath(path)
        painter.setBrush(QColor(color))
        for center in (QPointF(5.5, 4), QPointF(5.5, 14), QPointF(11.5, 5.5)):
            painter.drawEllipse(center, 1.4, 1.4)
    return QIcon(pixmap)


def editor_icon(color: str) -> QIcon:
    """Generic code-editor glyph (angle brackets) - deliberately not the
    PyCharm logo, per the brief's instruction not to copy third-party
    brand artwork."""
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        left = QPainterPath()
        left.moveTo(7.5, 4.5)
        left.lineTo(3, 9)
        left.lineTo(7.5, 13.5)
        painter.drawPath(left)
        right = QPainterPath()
        right.moveTo(11.5, 4.5)
        right.lineTo(16, 9)
        right.lineTo(11.5, 13.5)
        painter.drawPath(right)
    return QIcon(pixmap)


def database_icon(color: str) -> QIcon:
    """Generic database/table glyph - deliberately not the TablePlus
    logo, per the brief's instruction not to copy third-party brand
    artwork."""
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(3, 3, 13, 4.5))
        painter.drawLine(QPointF(3, 5.25), QPointF(3, 13.5))
        painter.drawLine(QPointF(16, 5.25), QPointF(16, 13.5))
        bottom = QPainterPath()
        bottom.moveTo(3, 13.5)
        bottom.cubicTo(3, 15, 16, 15, 16, 13.5)
        painter.drawPath(bottom)
        middle = QPainterPath()
        middle.moveTo(3, 9.3)
        middle.cubicTo(3, 10.8, 16, 10.8, 16, 9.3)
        painter.drawPath(middle)
    return QIcon(pixmap)


def folder_icon(color: str) -> QIcon:
    """Generic file-manager glyph - deliberately not the macOS Finder
    icon, per the brief's instruction not to copy third-party brand
    artwork."""
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(3, 6)
        path.lineTo(3, 14)
        path.lineTo(16, 14)
        path.lineTo(16, 7.5)
        path.lineTo(9, 7.5)
        path.lineTo(7.5, 5.5)
        path.lineTo(3, 5.5)
        path.closeSubpath()
        painter.drawPath(path)
    return QIcon(pixmap)


def terminal_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(2.5, 3.5, 14, 12), 2, 2)
        prompt_pen = QPen(QColor(color), 1.6)
        prompt_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        prompt_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(prompt_pen)
        chevron = QPainterPath()
        chevron.moveTo(5.5, 7)
        chevron.lineTo(8.5, 9.5)
        chevron.lineTo(5.5, 12)
        painter.drawPath(chevron)
        painter.drawLine(QPointF(10, 12.3), QPointF(13.5, 12.3))
    return QIcon(pixmap)


# ---- sidebar navigation (Stage N.1: consistent monoline set, replacing
# Qt's generic QStyle.standardIcon() fallbacks previously used in the
# main window's navigation list) -------------------------------------


def dashboard_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for rect in (
            QRectF(2.5, 2.5, 6, 6),
            QRectF(9.5, 2.5, 6, 6),
            QRectF(2.5, 9.5, 6, 6),
            QRectF(9.5, 9.5, 6, 6),
        ):
            painter.drawRoundedRect(rect, 1.4, 1.4)
    return QIcon(pixmap)


def containers_icon(color: str) -> QIcon:
    """A simple isometric box - deliberately generic, not any specific
    container-runtime logo."""
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        box = QPainterPath()
        box.moveTo(9, 2.5)
        box.lineTo(15, 5.8)
        box.lineTo(15, 12.2)
        box.lineTo(9, 15.5)
        box.lineTo(3, 12.2)
        box.lineTo(3, 5.8)
        box.closeSubpath()
        painter.drawPath(box)
        seams = QPainterPath()
        seams.moveTo(3, 5.8)
        seams.lineTo(9, 9)
        seams.lineTo(15, 5.8)
        seams.moveTo(9, 9)
        seams.lineTo(9, 15.5)
        painter.drawPath(seams)
    return QIcon(pixmap)


def logs_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(3, 2.5, 12, 13), 1.6, 1.6)
        for y in (6, 9, 12):
            painter.drawLine(QPointF(5.5, y), QPointF(12.5, y))
    return QIcon(pixmap)


def history_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # An open arc (not a full circle) so the trailing arrowhead reads
        # as "turning back in time", not a stray mark next to a clock.
        painter.drawArc(QRectF(2.5, 2.5, 13, 13), 55 * 16, 275 * 16)
        arrow = QPainterPath()
        arrow.moveTo(4.3, 3.6)
        arrow.lineTo(2.6, 5.6)
        arrow.lineTo(6, 6.2)
        painter.fillPath(arrow, QColor(color))
        hands = QPainterPath()
        hands.moveTo(9, 6.2)
        hands.lineTo(9, 9.3)
        hands.lineTo(11.5, 11)
        painter.drawPath(hands)
    return QIcon(pixmap)


def settings_icon(color: str) -> QIcon:
    pixmap, painter = _canvas()
    with painter:
        pen = QPen(QColor(color), 1.5)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(5.3, 5.3, 7.4, 7.4))
        cx, cy, r1, r2 = 9, 9, 6.6, 7.9
        for i in range(8):
            angle = math.radians(i * 45)
            x1, y1 = cx + r1 * math.cos(angle), cy + r1 * math.sin(angle)
            x2, y2 = cx + r2 * math.cos(angle), cy + r2 * math.sin(angle)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    return QIcon(pixmap)
