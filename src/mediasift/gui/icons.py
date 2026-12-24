"""The window's icons: the program's own, from its one picture, and the plain sound symbol,
drawn by Qt."""

from __future__ import annotations

from importlib import resources

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

ICON_SIDES = (16, 24, 32, 48, 64, 128, 256)


def sound_icon(side: int) -> QIcon:
    """Two joined notes in the text colour, on nothing, so it fits a light and a dark theme."""
    pixmap = QPixmap(side, side)
    pixmap.fill(Qt.GlobalColor.transparent)
    colour = QApplication.palette().text().color()
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(side / 96, side / 96)  # drawn on a square of 96
    painter.setPen(QPen(colour, 5))
    painter.drawLine(QPointF(38, 68), QPointF(38, 28))
    painter.drawLine(QPointF(70, 60), QPointF(70, 20))
    painter.setPen(QPen(colour, 10))
    painter.drawLine(QPointF(40, 30), QPointF(68, 23))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawEllipse(QRectF(20, 60, 21, 16))
    painter.drawEllipse(QRectF(52, 52, 21, 16))
    painter.end()
    return QIcon(pixmap)


def app_icon() -> QIcon:
    """The program's icon, drawn from the one picture it has: the phone page's ``icon.svg``."""
    source = resources.files("mediasift.web").joinpath("static", "icon.svg")
    renderer = QSvgRenderer(QByteArray(source.read_bytes()))
    icon = QIcon()
    for side in ICON_SIDES:
        pixmap = QPixmap(side, side)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        icon.addPixmap(pixmap)
    return icon
