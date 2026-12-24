"""The shared timeline of the A/B player, drawn: a waveform for each file, and the time below.

Everything here runs left to right, in a right-to-left window too: time does not flip, as in
every player.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from mediasift.api import MemberInfo, Waveform
from mediasift.gui.common import clock

LANE_HEIGHT = 64
RULER_HEIGHT = 20
TICK_ROOM = 70
"""Pixels between two times on the ruler, at least."""
TICK_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400)
QUIET_CONTRAST = 3.0
"""The least a waveform stands out from its ground: what WCAG asks of a graphic."""
CHOSEN_CONTRAST = 4.5
"""The chosen file's waveform stands out more than the others, besides having the colour of
the selection."""


def contrast(one: QColor, other: QColor) -> float:
    """The contrast ratio of two colours as WCAG defines it: 1 (same) to 21."""

    def luminance(colour: QColor) -> float:
        parts = (colour.redF(), colour.greenF(), colour.blueF())
        red, green, blue = (
            part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    low, high = sorted((luminance(one), luminance(other)))
    return (high + 0.05) / (low + 0.05)


def standing_out(colour: QColor, ground: QColor, text: QColor, ratio: float) -> QColor:
    """``colour``, moved towards the text's colour just as far as it takes to have ``ratio``
    against ``ground``. So it stays the palette's own, in a light window and a dark one."""
    for step in range(21):
        part = step / 20
        mixed = QColor(
            round(colour.red() + (text.red() - colour.red()) * part),
            round(colour.green() + (text.green() - colour.green()) * part),
            round(colour.blue() + (text.blue() - colour.blue()) * part),
        )
        if contrast(mixed, ground) >= ratio:
            break
    return mixed


def wave_colour(palette: QPalette, chosen: bool) -> QColor:
    """The colour of a waveform: a grey between ground and text for the files not chosen."""
    role = QPalette.ColorRole
    ground, text = palette.color(role.Base), palette.color(role.Text)
    if chosen:
        return standing_out(palette.color(role.Highlight), ground, text, CHOSEN_CONTRAST)
    return standing_out(ground, ground, text, QUIET_CONTRAST)


@dataclass(frozen=True, slots=True)
class Placed:
    """Where one file lies on the shared timeline: it starts at ``start`` seconds."""

    start: float = 0.0
    duration: float | None = None

    @property
    def end(self) -> float:
        return self.start + (self.duration or 0.0)


def place(members: Sequence[MemberInfo], durations: Sequence[float | None]) -> list[Placed]:
    """Put the files where the same moment of the recording is at the same place.

    A file's offset is what must be added to a time in the centre to find the same moment in
    that file. So a file that begins with 2 s the others lack starts 2 s before them; the
    timeline begins where the first file begins.
    """
    offsets = [member.offset or 0.0 for member in members]
    base = max([0.0, *offsets])
    return [
        Placed(base - offset, duration) for offset, duration in zip(offsets, durations, strict=True)
    ]


def timeline_length(placed: Sequence[Placed]) -> float:
    return max((one.end for one in placed if one.duration), default=0.0)


def tick_step(length: float, width: float) -> int:
    """Seconds between two times written on a ruler of ``width`` pixels for ``length`` s."""
    wanted = length * TICK_ROOM / max(1.0, width)
    return next((step for step in TICK_STEPS if step >= wanted), TICK_STEPS[-1])


class TimeStrip(QWidget):
    """A strip along the timeline. ``sought``: the moment pressed or dragged to; ``dropped``:
    the mouse button was let go."""

    sought = Signal(float)
    dropped = Signal()

    def __init__(self, height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(height)
        self.length = 0.0

    def sizeHint(self) -> QSize:
        return QSize(400, self.height())

    def set_length(self, length: float) -> None:
        self.length = length
        self.update()

    def x_of(self, seconds: float) -> float:
        return seconds / self.length * self.width() if self.length > 0 else 0.0

    def time_at(self, x: float) -> float:
        return min(max(0.0, x / max(1, self.width())), 1.0) * self.length

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.length > 0:
            self.sought.emit(self.time_at(event.position().x()))
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self.length > 0:
            self.sought.emit(self.time_at(event.position().x()))
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.dropped.emit()
            event.accept()


class Lane(TimeStrip):
    """The waveform of one file at its place on the timeline, and a line at the position."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(LANE_HEIGHT, parent)
        self.setObjectName("soundLane")
        self.placed = Placed()
        self.waveform: Waveform | None = None
        self.text = ""  # shown while there is no waveform
        self.position = 0.0
        self.is_current = False
        self._drawn: QPixmap | None = None  # the waveform, drawn again only when it changes

    def show_wave(self, waveform: Waveform | None, text: str = "") -> None:
        self.waveform, self.text = waveform, text
        self._redraw()

    def set_placed(self, placed: Placed, length: float) -> None:
        self.placed = placed
        self.set_length(length)
        self._redraw()

    def set_position(self, position: float) -> None:
        self.position = position
        self.update()

    def set_current(self, current: bool) -> None:
        self.is_current = current
        self._redraw()

    def _redraw(self) -> None:
        self._drawn = None
        self.update()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._redraw()  # the drawn waveform still has the colours of before

    def paintEvent(self, _event: QPaintEvent) -> None:
        ratio = self.devicePixelRatioF()
        size = (self.size().toSizeF() * ratio).toSize()
        if self._drawn is None or self._drawn.size() != size:
            self._drawn = QPixmap(size)
            self._drawn.setDevicePixelRatio(ratio)
            self._draw_wave(self._drawn)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._drawn)
        if self.length > 0:
            x = self.x_of(self.position)
            painter.setPen(QPen(QColor("#c62828"), 2))
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        painter.end()

    def _draw_wave(self, target: QPixmap) -> None:
        palette = self.palette()
        role = QPalette.ColorRole
        target.fill(palette.color(role.Base))
        colour = wave_colour(palette, self.is_current)
        painter = QPainter(target)
        if self.waveform is None or self.length <= 0:
            painter.setPen(palette.color(role.Text))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self.text)
            painter.end()
            return
        left = self.x_of(self.placed.start)
        width = self.x_of(self.placed.end) - left
        ground = QColor(colour)
        ground.setAlpha(30)  # where the file has sound at all, silence included
        painter.fillRect(QRectF(left, 0, width, self.height()), ground)
        painter.setPen(QPen(colour, 1))
        middle, half = self.height() / 2, self.height() / 2 - 2
        for x, low, high in columns(self.waveform.peaks, left, width):
            painter.drawLine(QPointF(x, middle - high * half), QPointF(x, middle - low * half))
        painter.end()


def columns(
    peaks: Sequence[tuple[float, float]], left: float, width: float
) -> list[tuple[float, float, float]]:
    """For each pixel from ``left`` on: x, and the lowest and highest sample it stands for."""
    count = math.ceil(width)
    if not peaks or count < 1:
        return []
    found = []
    for pixel in range(count):
        first = min(len(peaks) - 1, int(pixel / width * len(peaks)))
        last = max(first + 1, min(len(peaks), math.ceil((pixel + 1) / width * len(peaks))))
        part = peaks[first:last]
        found.append((left + pixel, min(low for low, _ in part), max(high for _, high in part)))
    return found


class Ruler(TimeStrip):
    """The times under the waveforms."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(RULER_HEIGHT, parent)
        self.setObjectName("soundRuler")

    def paintEvent(self, _event: QPaintEvent) -> None:
        if self.length <= 0:
            return
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))
        step = tick_step(self.length, self.width())
        for number in range(int(self.length // step) + 1):
            x = self.x_of(number * step)
            painter.drawLine(QPointF(x, 0), QPointF(x, 5))
            if x < self.width() - TICK_ROOM / 2:  # the last one would be cut off
                painter.drawText(QPointF(x + 3, self.height() - 5), clock(number * step))
        painter.end()
