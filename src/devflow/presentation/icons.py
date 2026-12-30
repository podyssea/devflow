from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def menu_bar_icon() -> QIcon:
    pixmap = QPixmap(36, 36)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(Qt.GlobalColor.black, 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        arrows = QPainterPath()
        arrows.moveTo(3, 7)
        arrows.cubicTo(4, 3.5, 10.5, 2.2, 14.5, 6.5)
        arrows.lineTo(14.5, 3.5)
        arrows.moveTo(14.5, 6.5)
        arrows.lineTo(11.25, 6.5)
        arrows.moveTo(15, 11)
        arrows.cubicTo(14, 14.5, 7.5, 15.8, 3.5, 11.5)
        arrows.lineTo(3.5, 14.5)
        arrows.moveTo(3.5, 11.5)
        arrows.lineTo(6.75, 11.5)
        painter.drawPath(arrows)
        painter.drawPoint(QPointF(9, 9))
    icon = QIcon(pixmap)
    icon.setIsMask(True)
    return icon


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
