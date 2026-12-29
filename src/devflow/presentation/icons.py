from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPen, QPixmap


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
