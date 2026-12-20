"""The videos of one group side by side, playing in step.

The window's Qt (PySide6-Essentials) has no multimedia module, so there is no video player
here: frames are decoded by ffmpeg (``api.load_video_frame``), through the window's one
picture loader (``gui.images``: plain decoding threads, results by weak reference), and shown
``PLAY_FPS`` times a second, without sound. That is enough to see that two files show the
same moments, which is what a person decides on.

Every pane shows the same moment of a shared timeline. For copies of a whole video the
moment is the same time in each; for a clip group the timeline is the long video's, and a
clip shows its own time ``t`` while the long video shows ``clip start + t`` (``Track``).

Frames are asked for at the size of the pane, kept in a small cache, and checked against
what each pane wants *now* when they arrive: a frame for a moment the slider has left is not
shown. A pane never has more than one frame on its way; when it arrives, the pane asks for
the moment wanted by then, so dragging the slider never piles up work.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QImage, QPainter, QPaintEvent, QPalette, QResizeEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QWidget,
)

from mediasift.api import VIDEO_CLIP, GroupInfo, MemberInfo, load_video_frame
from mediasift.gui.common import centre_first, clock, time_range
from mediasift.gui.compare.details import VIDEO_FIELDS
from mediasift.gui.compare.pane import PANE_MIN_WIDTH
from mediasift.gui.compare.view import CompareView
from mediasift.gui.i18n import tr
from mediasift.gui.images import FrameSource, ImageLoader, Key
from mediasift.gui.worker import LibraryWorker

STEP = 0.5
"""Seconds of one step back or forward: the matchers compare a sample every half second."""
PLAY_FPS = 4
"""Frames shown a second while playing. Time runs at its own speed when the frames keep up;
when they do not, playing waits for every pane, so the panes never drift apart."""
FRAME_CACHE = 64
"""Frames kept, at pane size: a few seconds of every pane, to step back and forth at once."""
SIDE_STEP = 128
"""Frames are asked for in sizes of this many pixels, so a small resize keeps the cache."""
MAX_SIDE = 1920
END_MARGIN = 0.1
"""Seconds before its end at which a video's last frame is asked for: past the end, ffmpeg
gives the first picture instead."""
RESIZE_DELAY_MS = 150


@dataclass(frozen=True, slots=True)
class Track:
    """Where one video's own time 0 lies on the shared timeline, and how long it is.

    A whole copy starts with the others and stays on its last frame after its end. A clip
    starts where it was found in the long video, and shows nothing outside its range.
    """

    offset: float = 0.0
    duration: float | None = None
    clip: bool = False

    @property
    def end(self) -> float | None:
        return None if self.duration is None else self.offset + self.duration

    def time_at(self, position: float) -> float | None:
        """The time of this video shown at ``position`` on the timeline; None for a clip at
        a moment it does not hold."""
        own = position - self.offset
        if self.clip and (own < 0 or (self.duration is not None and own > self.duration)):
            return None
        if self.duration is not None:
            own = min(own, self.duration - END_MARGIN)
        return max(0.0, own)


def tracks_for(group: GroupInfo, durations: Sequence[float | None] = ()) -> list[Track]:
    """The track of each member of ``group``, in its order.

    ``durations`` fills in lengths the members do not carry (from the files' details).
    """
    tracks = []
    for index, member in enumerate(group.members):
        known = durations[index] if index < len(durations) else None
        duration = member.duration if member.duration is not None else known
        span = member.clip_range if group.kind == VIDEO_CLIP and not member.centre else None
        if span is None:
            tracks.append(Track(0.0, duration))
        else:
            start, end = span
            tracks.append(Track(start, duration if duration is not None else end - start, True))
    return tracks


def timeline_length(tracks: Sequence[Track]) -> float:
    """Seconds of the shared timeline: up to the end of the longest video; 0 when unknown."""
    return max((end for track in tracks if (end := track.end) is not None), default=0.0)


def start_position(tracks: Sequence[Track]) -> float:
    """Where a group opens: the start of its first clip, so that every pane shows a frame;
    the beginning for copies of a whole video."""
    return next((track.offset for track in tracks if track.clip), 0.0)


def role_text(kind: str, member: MemberInfo) -> tuple[str, bool]:
    """A member's part in its group, and whether it must stand out (sound only)."""
    if kind == VIDEO_CLIP:
        if member.centre:
            length = "—" if member.duration is None else clock(member.duration)
            return tr("The full video ({length})", length=length), False
        if member.clip_range is not None:
            return tr(
                "A clip: {range} of the full video", range=time_range(*member.clip_range)
            ), False
        return tr("A clip of the full video"), False
    if member.by_sound:
        return (
            tr(
                "Sound only: the same sound from start to end, but another picture. It is "
                "never removed automatically: look at it before deciding."
            ),
            True,
        )
    if member.centre:
        return tr("The video the others were compared with"), False
    return tr("A copy: the same picture"), False


def ms(seconds: float) -> int:
    return round(seconds * 1000)


class Timeline(QSlider):
    """The shared timeline in milliseconds, with the clips' ranges marked under it.

    It runs left to right in a right-to-left window too: time does not flip, as in every
    player, and the marks must line up with the long video's own order. The window sets the
    direction of everything else; this widget keeps its own.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setObjectName("videoTimeline")
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keys stay with the review
        self.setSingleStep(ms(STEP))
        self.setPageStep(ms(10 * STEP))
        self.marks: tuple[tuple[float, float], ...] = ()

    def set_marks(self, ranges: Sequence[tuple[float, float]]) -> None:
        """Mark these ``(start, end)`` seconds: where the clips are in the long video."""
        self.marks = tuple(ranges)
        self.update()

    def x_of(self, seconds: float) -> float:
        """Where ``seconds`` is along the groove, in this widget's pixels."""
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        style = self.style()
        groove = style.subControlRect(
            QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderGroove, self
        )
        handle = style.subControlRect(
            QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, self
        )
        span = max(1, groove.width() - handle.width())
        offset = QStyle.sliderPositionFromValue(
            self.minimum(), self.maximum(), ms(seconds), span, option.upsideDown
        )
        return groove.x() + handle.width() / 2 + offset

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self.marks or self.maximum() <= self.minimum():
            return
        colour = self.palette().color(QPalette.ColorRole.Highlight)
        colour.setAlpha(140)
        painter = QPainter(self)
        for start, end in self.marks:
            left, right = self.x_of(start), self.x_of(end)
            painter.fillRect(QRectF(left, self.height() - 4, max(2.0, right - left), 4), colour)
        painter.end()


@dataclass(slots=True)
class _Slot:
    """What one pane wants to show, has on its way and shows; why it cannot play."""

    wanted: Key | None = None
    flying: Key | None = None
    shown: Key | None = None
    broken: str | None = None
    outside: bool = False


class VideoCompareView(CompareView):
    """The members of a video group, one pane each, played in step; their facts below.

    Kept from ``CompareView``: ``show_group``, ``group``, ``members``, ``current_index``,
    ``set_current``, ``update_decisions`` and the zoom commands. For playing: ``seek``,
    ``step_back``, ``step_forward``, ``play``, ``pause``, ``toggle_play``, ``position`` and
    ``length`` in seconds, ``playing``; ``frame_times`` and ``shown_times`` for what each
    pane should show and shows, and ``frame_shown`` as each frame appears.
    """

    fields = VIDEO_FIELDS
    position_changed = Signal(float)  # seconds on the timeline
    playing_changed = Signal(bool)
    frame_shown = Signal(int, float)  # pane index, the time of its video now shown

    def __init__(
        self,
        worker: LibraryWorker,
        parent: QWidget | None = None,
        *,
        frames: FrameSource = load_video_frame,
    ) -> None:
        loader = ImageLoader(FRAME_CACHE, frames=frames)
        super().__init__(worker, parent, loader=loader)
        loader.setParent(self)
        self.setObjectName("videoCompareView")
        self.loader.loaded.connect(self._frame_loaded)
        self.loader.failed.connect(self._frame_failed)
        self.tracks: list[Track] = []
        self._slots: list[_Slot] = []
        self.length = 0.0
        self.position = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(1000 // PLAY_FPS)
        self._timer.timeout.connect(self._tick)
        self._resized = QTimer(self)
        self._resized.setSingleShot(True)
        self._resized.setInterval(RESIZE_DELAY_MS)
        self._resized.timeout.connect(self._ask_again)
        self.media_layout.addWidget(self._build_player())
        self._set_player_enabled(False)

    def _build_player(self) -> QWidget:
        """Back, play, forward, the timeline and the time: left to right in any language,
        like the timeline itself, so "back" stays on the side of the beginning."""
        bar = QWidget()
        bar.setObjectName("videoControls")
        bar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.back_button = self._player_button(
            "videoBack", tr("Back"), tr("Half a second back"), self.step_back
        )
        self.play_button = self._player_button(
            "videoPlay",
            tr("Play"),
            tr("Play or pause (Space). Pictures only, a few a second, without sound."),
            self.toggle_play,
        )
        self.forward_button = self._player_button(
            "videoForward", tr("Forward"), tr("Half a second forward"), self.step_forward
        )
        self.timeline = Timeline()
        self.timeline.valueChanged.connect(self._slider_moved)
        self.time_label = QLabel("")
        self.time_label.setObjectName("videoTime")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in (self.back_button, self.play_button, self.forward_button):
            layout.addWidget(widget)
        layout.addWidget(self.timeline, 1)
        layout.addWidget(self.time_label)
        return bar

    def _player_button(
        self, name: str, text: str, tip: str, slot: Callable[[], None]
    ) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setToolTip(tip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Space plays; it never presses a button
        button.clicked.connect(slot)
        return button

    def _set_player_enabled(self, enabled: bool) -> None:
        for widget in (self.back_button, self.play_button, self.forward_button, self.timeline):
            widget.setEnabled(enabled)

    # --- the group ---

    def show_group(self, group: GroupInfo | None) -> None:
        """Show ``group``, the centre first, at the start of its first clip (or at 0)."""
        self.pause()
        if group is not None:
            group = replace(group, members=tuple(centre_first(group.members)))
        self._slots = []
        self.tracks = []
        super().show_group(group)
        if group is None or not group.members:
            self._set_timeline([])
            return
        self._slots = [_Slot() for _ in group.members]
        for pane, member in zip(self.panes, group.members, strict=True):
            text, warn = role_text(group.kind, member)
            pane.set_role(text, warn=warn, detail=member.match_note)
        self._set_timeline(tracks_for(group))
        self.seek(start_position(self.tracks))

    def _first_picture(self, index: int, member: MemberInfo) -> None:
        """No poster: the frame of the moment shown comes when the group is placed on it."""

    def _set_timeline(self, tracks: list[Track]) -> None:
        self.tracks = tracks
        self.length = timeline_length(tracks)
        self.timeline.blockSignals(True)
        self.timeline.setRange(0, ms(self.length))
        self.timeline.blockSignals(False)
        self.timeline.set_marks([(t.offset, t.end) for t in tracks if t.clip and t.end is not None])
        self._set_player_enabled(self.length > 0)
        self._show_position()

    def _details_read(self, generation: int, result: object) -> None:
        """Lengths the group did not carry come with the details: the timeline grows."""
        super()._details_read(generation, result)
        if generation != self._generation or self.group is None or not self.details:
            return
        if all(track.duration is not None for track in self.tracks):
            return
        durations = [None if d is None else d.duration for d in self.details]
        self._set_timeline(tracks_for(self.group, durations))
        self.seek(self.position)

    # --- where on the timeline ---

    def seek(self, position: float) -> None:
        """Show the moment ``position`` seconds into the timeline in every pane."""
        self.position = min(max(0.0, position), self.length)
        self._show_position()
        for index in range(len(self._slots)):
            self._want(index)
        self.position_changed.emit(self.position)

    def step_back(self) -> None:
        self.seek(self.position - STEP)

    def step_forward(self) -> None:
        self.seek(self.position + STEP)

    def _slider_moved(self, value: int) -> None:
        self.seek(value / 1000)

    def _show_position(self) -> None:
        self.timeline.blockSignals(True)
        self.timeline.setValue(ms(self.position))
        self.timeline.blockSignals(False)
        self.time_label.setText(f"{clock(self.position)} / {clock(self.length)}")

    def frame_times(self) -> list[float | None]:
        """The time of each pane's video it should show now (None: nothing there)."""
        return [None if slot.wanted is None else slot.wanted[2] / 1000 for slot in self._slots]

    def shown_times(self) -> list[float | None]:
        """The time of the frame each pane shows (None: none, or a message)."""
        return [None if slot.shown is None else slot.shown[2] / 1000 for slot in self._slots]

    @property
    def ready(self) -> bool:
        """True when every pane shows the moment wanted (or cannot show anything)."""
        return all(
            slot.broken is not None or slot.wanted is None or slot.shown == slot.wanted
            for slot in self._slots
        )

    # --- playing ---

    @property
    def playing(self) -> bool:
        return self._timer.isActive()

    def play(self) -> None:
        """Play from here, or from the start when at the end."""
        if self.length <= 0 or self.playing:
            return
        if self.position >= self.length:
            self.seek(0.0)
        self._timer.start()
        self.play_button.setText(tr("Pause"))
        self.playing_changed.emit(True)

    def pause(self) -> None:
        if not self.playing:
            return
        self._timer.stop()
        self.play_button.setText(tr("Play"))
        self.playing_changed.emit(False)

    def toggle_play(self) -> None:
        if self.playing:
            self.pause()
        else:
            self.play()

    def _tick(self) -> None:
        """The next moment, once every pane shows this one; stop at the end."""
        if not self.ready:
            return
        self.seek(min(self.length, self.position + 1 / PLAY_FPS))
        if self.position >= self.length:
            self.pause()

    def hideEvent(self, event: QHideEvent) -> None:
        self.pause()  # nobody watches: decode nothing more
        super().hideEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._slots:
            self._resized.start()  # frames of the new size once the resizing stops

    def _ask_again(self) -> None:
        for index in range(len(self._slots)):
            self._want(index)

    # --- frames ---

    def _side(self) -> int:
        """The frame size for the panes: the longer side a pane's picture gets, in steps.

        Worked out from the row of panes rather than a pane's own size, which is not known
        until Qt has laid a new pane out: the first frames would be asked for too small.
        """
        room = self.scroll_area.viewport()
        count = max(1, len(self.panes))
        width = max(PANE_MIN_WIDTH, room.width() / count)
        longest = max(width, room.height()) * (room.devicePixelRatioF() or 1.0)
        return min(MAX_SIDE, max(1, math.ceil(longest / SIDE_STEP)) * SIDE_STEP)

    def _want(self, index: int) -> None:
        """Make pane ``index`` show the current moment: at once from the cache, else by
        asking for it unless a frame of this pane is already on its way."""
        slot, pane, track = self._slots[index], self.panes[index], self.tracks[index]
        if slot.broken is not None:
            return
        own = track.time_at(self.position)
        if own is None:
            slot.wanted = None
            if not slot.outside:
                slot.outside, slot.shown = True, None
                pane.show_message(
                    tr(
                        "Not in this clip, which shows {range} of the full video.",
                        range=time_range(track.offset, track.end or track.offset),
                    )
                )
            return
        key = self.loader.frame_key(pane.member.path, self._side(), own)
        slot.wanted = key
        if key == slot.shown:
            return
        image = self.loader.cached_key(key)
        if image is not None:
            self._show_frame(index, key, image)
        elif (error := self.loader.error_key(key)) is not None:
            self._break(index, error)
        elif slot.flying is None:
            slot.flying = key
            self.loader.request_key(key)

    def _frame_loaded(self, key: object, image: object) -> None:
        if not isinstance(key, tuple) or not isinstance(image, QImage):
            return
        for index, slot in enumerate(self._slots):
            if slot.flying != key:
                continue
            slot.flying = None
            if slot.wanted is not None and slot.wanted == key:
                self._show_frame(index, slot.wanted, image)
            else:
                self._want(index)  # late: the moment moved on; ask for the one wanted now

    def _frame_failed(self, key: object, message: str) -> None:
        for index, slot in enumerate(self._slots):
            if slot.flying == key:
                slot.flying = None
                self._break(index, message)

    def _show_frame(self, index: int, key: Key, image: QImage) -> None:
        slot = self._slots[index]
        slot.shown, slot.outside = key, False
        pane = self.panes[index]
        pane.show_image(image)
        self._sync_new_picture(pane)
        self.frame_shown.emit(index, key[2] / 1000)

    def _break(self, index: int, message: str) -> None:
        """This video cannot be played: say why once, and ask for no more of its frames."""
        slot = self._slots[index]
        slot.broken, slot.wanted, slot.shown, slot.outside = message, None, None, False
        self.panes[index].show_message(tr("This video cannot be played: {reason}", reason=message))
