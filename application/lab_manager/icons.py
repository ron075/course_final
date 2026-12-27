from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def labmanager_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#174766"))
    painter.drawRoundedRect(QRectF(3, 3, 58, 58), 14, 14)

    liquid = QPainterPath()
    liquid.moveTo(22, 38)
    liquid.lineTo(42, 38)
    liquid.lineTo(48, 47)
    liquid.cubicTo(50, 51, 46, 54, 41, 54)
    liquid.lineTo(23, 54)
    liquid.cubicTo(18, 54, 14, 51, 16, 47)
    liquid.closeSubpath()
    painter.setBrush(QColor("#42c6c8"))
    painter.drawPath(liquid)

    outline = QPainterPath()
    outline.moveTo(25, 14)
    outline.lineTo(25, 27)
    outline.lineTo(15, 45)
    outline.cubicTo(12, 50, 17, 54, 23, 54)
    outline.lineTo(41, 54)
    outline.cubicTo(47, 54, 52, 50, 49, 45)
    outline.lineTo(39, 27)
    outline.lineTo(39, 14)
    outline.moveTo(22, 14)
    outline.lineTo(42, 14)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(
        QColor("#f4fbff"), 3.5, Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
    ))
    painter.drawPath(outline)
    painter.end()
    return QIcon(pixmap)
