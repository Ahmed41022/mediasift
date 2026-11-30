"""The shared view of the compare panes, in terms that mean the same for every picture.

Copies of one photo come in different pixel sizes (a 4000 px original next to a 1600 px
messenger copy), so panes cannot share a scale in pixels. They share a *relative* view:

- ``zoom`` is a factor of each picture's own fit-to-pane scale (1 shows the whole picture);
- ``cx, cy`` is the point at the centre of the pane, in picture coordinates from 0 to 1.

Each pane turns that into its own pixels. Nothing here needs Qt, so the arithmetic is tested
without a window.
"""

from __future__ import annotations

from dataclasses import dataclass

MIN_ZOOM = 1 / 32
MAX_ZOOM = 64.0
STEP = 1.25  # one press of + or -, one notch of the wheel


@dataclass(frozen=True, slots=True)
class ViewState:
    """Relative zoom and the visible centre, the same for every pane."""

    zoom: float = 1.0
    cx: float = 0.5
    cy: float = 0.5


FIT = ViewState()


def clamp_zoom(zoom: float) -> float:
    return min(MAX_ZOOM, max(MIN_ZOOM, zoom))


def clamp_axis(centre: float, shown: float, room: float) -> float:
    """Keep the picture covering the pane along one axis, or centred when it is smaller.

    ``shown`` is the picture's length on screen and ``room`` the pane's, in the same unit.
    """
    if shown <= room or shown <= 0:
        return 0.5
    half = room / (2 * shown)
    return min(1 - half, max(half, centre))


def zoom_about(
    state: ViewState, factor: float, anchor: tuple[float, float], shown: tuple[float, float]
) -> ViewState:
    """Zoom by ``factor`` keeping the picture point under ``anchor`` where it is.

    ``anchor`` is the offset of the pointer from the pane's centre and ``shown`` the
    picture's size on screen before zooming, both in screen pixels. The centre that comes
    back is not clamped yet: the pane does that, as only it knows its size.
    """
    zoom = clamp_zoom(state.zoom * factor)
    real = zoom / state.zoom
    width, height = shown
    if width <= 0 or height <= 0:
        return ViewState(zoom, state.cx, state.cy)
    dx, dy = anchor
    # The point under the pointer is centre + offset / size; it must stay there afterwards.
    cx = state.cx + dx / width - dx / (width * real)
    cy = state.cy + dy / height - dy / (height * real)
    return ViewState(zoom, cx, cy)


def pan(state: ViewState, delta: tuple[float, float], shown: tuple[float, float]) -> ViewState:
    """Move the picture by ``delta`` screen pixels (the way a hand drags it)."""
    width, height = shown
    cx = state.cx - delta[0] / width if width > 0 else state.cx
    cy = state.cy - delta[1] / height if height > 0 else state.cy
    return ViewState(state.zoom, cx, cy)
