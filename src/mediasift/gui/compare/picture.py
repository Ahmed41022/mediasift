"""One picture that can be zoomed and panned, in the relative terms of ``ViewState``."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from mediasift.gui.compare.viewstate import (
    STEP,
    ViewState,
    clamp_axis,
    clamp_zoom,
    pan,
    zoom_about,
)

# Past this many screen pixels per picture pixel, pixels are drawn as squares: someone
# zoomed that far wants to see the pixels, not a smoothed guess.
_SMOOTH_UNTIL = 2.0


class PictureView(QWidget):
    """Draws a picture at a ``ViewState``. User changes are announced; set_view is silent.

    ``view_changed`` fires only for what the person did here (wheel, drag), never for
    ``set_view``: that is how the compare view passes one pane's view to the others without
    the others answering back.
    """

    view_changed = Signal(object)  # ViewState
    pressed = Signal()
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("comparePicture")
        self.setMinimumSize(160, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._pixmap: QPixmap | None = None
        # The view asked for; what is drawn is this clamped to the pane's size at that moment,
        # so a resize or a late picture never loses the shared centre.
        self._wanted = ViewState()
        self._original_long = 0  # long side of the file itself, 0 while unknown
        self._source_scale = 1.0  # pixels of the file per pixel of the preview
        self._drag_from: QPointF | None = None
        self._dragged = False

    # --- what is shown ---

    @property
    def has_picture(self) -> bool:
        return self._pixmap is not None

    @property
    def state(self) -> ViewState:
        """The view drawn now: the one asked for, kept inside the picture."""
        return self._clamped(self._wanted)

    def picture_size(self) -> QSize:
        """Size of the preview in its own pixels (empty without a picture)."""
        return QSize() if self._pixmap is None else self._pixmap.size()

    def set_image(self, image: QImage | None) -> None:
        self._pixmap = None if image is None or image.isNull() else QPixmap.fromImage(image)
        self._update_source_scale()
        self.update()

    def set_original_size(self, width: int | None, height: int | None) -> None:
        """The file's own pixel size, so that 100% means one pixel of the file.

        The long sides are compared, so a picture turned upright by its orientation tag
        gives the same answer.
        """
        self._original_long = max(width or 0, height or 0)
        self._update_source_scale()

    def set_view(self, state: ViewState) -> None:
        """Show ``state`` (clamped to this pane) without announcing it."""
        self._wanted = ViewState(clamp_zoom(state.zoom), state.cx, state.cy)
        self.update()

    # --- scales ---

    def fit_scale(self) -> float:
        """Screen pixels per preview pixel when the whole picture just fits."""
        if self._pixmap is None or self._pixmap.width() == 0 or self._pixmap.height() == 0:
            return 1.0
        return min(self.width() / self._pixmap.width(), self.height() / self._pixmap.height())

    def scale(self) -> float:
        """Screen pixels per preview pixel now."""
        return self.fit_scale() * self._wanted.zoom

    def actual_size_zoom(self) -> float | None:
        """The relative zoom at which one pixel of the file is one pixel of the screen."""
        if self._pixmap is None:
            return None
        ratio = self.devicePixelRatioF() or 1.0
        return self._source_scale / (ratio * self.fit_scale())

    def shown_size(self, state: ViewState | None = None) -> tuple[float, float]:
        """The picture's size on screen at ``state`` (the current one by default)."""
        if self._pixmap is None:
            return (0.0, 0.0)
        zoom = (state or self._wanted).zoom
        factor = self.fit_scale() * zoom
        return (self._pixmap.width() * factor, self._pixmap.height() * factor)

    def picture_rect(self) -> QRectF:
        """Where the whole picture lands on the widget now (mostly outside when zoomed)."""
        width, height = self.shown_size()
        state = self.state
        left = self.width() / 2 - state.cx * width
        top = self.height() / 2 - state.cy * height
        return QRectF(left, top, width, height)

    # --- user changes ---

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        """Zoom about ``anchor`` (widget coordinates; the centre by default) and announce it."""
        centre = QPointF(self.width() / 2, self.height() / 2)
        offset = (anchor or centre) - centre
        moved = zoom_about(self.state, factor, (offset.x(), offset.y()), self.shown_size())
        self._announce(moved)

    def pan_by(self, dx: float, dy: float) -> None:
        self._announce(pan(self.state, (dx, dy), self.shown_size()))

    def can_pan(self) -> bool:
        width, height = self.shown_size()
        return width > self.width() + 0.5 or height > self.height() + 0.5

    def _announce(self, state: ViewState) -> None:
        clamped = self._clamped(state)
        if clamped == self.state:
            return
        self._wanted = clamped
        self.update()
        self.view_changed.emit(clamped)

    def _clamped(self, state: ViewState) -> ViewState:
        zoom = clamp_zoom(state.zoom)
        width, height = self.shown_size(ViewState(zoom))
        return ViewState(
            zoom,
            clamp_axis(state.cx, width, self.width()),
            clamp_axis(state.cy, height, self.height()),
        )

    def _update_source_scale(self) -> None:
        long_side = 0 if self._pixmap is None else max(self._pixmap.width(), self._pixmap.height())
        known = self._original_long and long_side
        self._source_scale = self._original_long / long_side if known else 1.0

    # --- Qt events ---

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._pixmap is None:
            return
        painter = QPainter(self)
        smooth = self.scale() < _SMOOTH_UNTIL
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, smooth)
        painter.drawPixmap(self.picture_rect(), self._pixmap, QRectF(self._pixmap.rect()))
        painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:
        steps = event.angleDelta().y() / 120
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if steps:
                self.zoom_by(STEP**steps, event.position())
            event.accept()
            return
        if not self.can_pan():
            event.ignore()  # nothing to move: let the row of panes scroll instead
            return
        delta = event.pixelDelta()
        if delta.isNull():
            angle = event.angleDelta()
            line = QApplication.wheelScrollLines() * 20 / 120
            dx, dy = angle.x() * line, angle.y() * line
        else:
            dx, dy = float(delta.x()), float(delta.y())
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            dx, dy = dy, dx
        self.pan_by(dx, dy)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self._drag_from = event.position()
        self._dragged = False
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.pressed.emit()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_from is None:
            super().mouseMoveEvent(event)
            return
        delta = event.position() - self._drag_from
        if not self._dragged and delta.manhattanLength() < QApplication.startDragDistance():
            return
        self._dragged = True
        self._drag_from = event.position()
        self.pan_by(delta.x(), delta.y())
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_from is None or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._drag_from = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if not self._dragged:
            self.clicked.emit()
        event.accept()
