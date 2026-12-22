"""The sound files of one group under each other, played one at a time: the A/B player.

Each file has its waveform on one shared timeline, moved so that the same moment of the
recording is at the same place (``waves.place``). Switching to another file while playing
goes on at the same moment of the *recording*, which is another time in the file when one of
them starts later. That is what lets a person hear a difference.

The sound itself is ``gui.sound``: this view starts and stops a ``Run`` and looks at it every
``POLL_MS``; it never waits for one. Where nothing can be heard the position still runs and a
line says why. Nothing plays, and no file is kept open, once the view is hidden: another
page, another group and the apply panel all hide or empty it.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace
from functools import partial

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QMouseEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import GroupInfo, MemberInfo, Waveform
from mediasift.gui.common import WARNING_STYLE, centre_first, clock, describe_error
from mediasift.gui.compare.details import AUDIO_FIELDS
from mediasift.gui.compare.pane import PANE_MIN_WIDTH
from mediasift.gui.compare.view import CompareView
from mediasift.gui.compare.waves import Lane, Placed, Ruler, place, timeline_length
from mediasift.gui.i18n import is_right_to_left, isolate, isolate_left_to_right, tr
from mediasift.gui.sound import NO_DEVICE, NO_PROGRAM, PROGRAM_NAMES, Part, Player, Run
from mediasift.gui.soundtext import match_text, open_question
from mediasift.gui.waveforms import WaveformLoader
from mediasift.gui.worker import LibraryWorker

STEP = 5.0
"""Seconds of one step back or forward."""
POLL_MS = 50
COVER_SIDE = 80
LOUDER_DB = 3.0
"""A difference in level people hear, and take for better sound."""


def peak_level(waveform: Waveform) -> float | None:
    """The loudest sample in dB below full scale (0 is the loudest there is); None: silence."""
    peak = max((max(abs(low), abs(high)) for low, high in waveform.peaks), default=0.0)
    return 20 * math.log10(peak) if peak > 0.0001 else None


def level_text(waveform: Waveform) -> str:
    level = peak_level(waveform)
    if level is None:
        return tr("silent")
    text = f"{min(level, 0.0) + 0.0:.1f}"  # the minus belongs before the number in Arabic too
    return tr("peak {level} dB", level=isolate_left_to_right(text) if is_right_to_left() else text)


def silence_text(kind: str) -> str:
    """Why nothing is heard, and what still works."""
    if kind == NO_DEVICE:
        why = tr("Nothing is heard: this computer has no sound output.")
    elif kind == NO_PROGRAM:
        why = tr(
            "Nothing is heard: none of these programs is installed: {programs}.",
            programs=PROGRAM_NAMES,
        )
    else:
        why = tr("Nothing is heard: the sound output does not work.")
    return why + " " + tr("The waveforms and the position still work.")


class Caption(QLabel):
    """The line over a waveform; a click chooses the file."""

    clicked = Signal()

    def __init__(self) -> None:
        super().__init__("")
        self.setObjectName("soundCaption")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit()
        event.accept()


class AudioCompareView(CompareView):
    """The members of a sound group, played in turn at the same moment; their facts below.

    Kept from ``CompareView``: ``show_group``, ``group``, ``members``, ``current_index``,
    ``set_current`` (which also switches the sound) and ``update_decisions``. For playing:
    ``play``, ``pause``, ``toggle_play``, ``seek``, ``position`` and ``length`` in seconds of
    the shared timeline, ``playing``. ``player`` and ``waveforms`` can be given by a test.
    """

    fields = AUDIO_FIELDS
    playing_changed = Signal(bool)

    def __init__(
        self,
        worker: LibraryWorker,
        parent: QWidget | None = None,
        *,
        player: Player | None = None,
        waveforms: WaveformLoader | None = None,
    ) -> None:
        super().__init__(worker, parent)
        self.setObjectName("audioCompareView")
        self.player = player if player is not None else Player()
        self.waveforms = waveforms if waveforms is not None else WaveformLoader(self)
        self.waveforms.loaded.connect(self._wave_loaded)
        self.waveforms.failed.connect(self._wave_failed)
        self.placed: list[Placed] = []
        self.lanes: list[Lane] = []
        self.captions: list[Caption] = []
        self.length = 0.0
        self.position = 0.0
        self._run: Run | None = None
        self._part: Part | None = None
        self._played_from = 0.0  # where on the timeline the run began
        self._dragged = False  # the sound rests while the position is dragged
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._look)
        for button in self.buttons.values():
            button.hide()  # nothing to zoom
        self._build_player()
        self._set_player_enabled(False)

    # --- building ---

    def _build_player(self) -> None:
        self.listen_note = QLabel("")
        self.listen_note.setObjectName("listenNote")
        self.listen_note.setWordWrap(True)
        self.listen_note.setStyleSheet(WARNING_STYLE)
        self.listen_note.hide()
        self.loudness_note = self._note("loudnessNote")
        self.sound_note = self._note("soundNote")
        self.ruler = Ruler()
        self._connect_strip(self.ruler)
        tracks = QWidget()
        self._tracks = QVBoxLayout(tracks)
        self._tracks.setContentsMargins(0, 0, 0, 0)
        self._tracks.setSpacing(2)
        self._tracks.addWidget(self.ruler)
        self._tracks.addStretch(1)
        self.track_area = QScrollArea()
        self.track_area.setObjectName("soundTracks")
        self.track_area.setWidgetResizable(True)
        self.track_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.track_area.setWidget(tracks)
        self.media_layout.setStretch(0, 0)  # the panes are as high as their texts
        for widget in (self.listen_note, self._build_controls(), self.sound_note):
            self.media_layout.addWidget(widget)
        self.media_layout.addWidget(self.loudness_note)
        self.media_layout.addWidget(self.track_area, 1)

    @staticmethod
    def _note(name: str) -> QLabel:
        label = QLabel("")
        label.setObjectName(name)
        label.setWordWrap(True)
        label.hide()
        return label

    def _build_controls(self) -> QWidget:
        """Back, play, forward and the time: left to right in any language, like the
        timeline."""
        bar = QWidget()
        bar.setObjectName("soundControls")
        bar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.back_button = self._button(
            "soundBack", tr("Back"), tr("Five seconds back"), self.step_back
        )
        self.play_button = self._button(
            "soundPlay",
            tr("Play"),
            tr("Play or pause (Space). The keys 1 to 9 switch to another file."),
            self.toggle_play,
        )
        self.forward_button = self._button(
            "soundForward", tr("Forward"), tr("Five seconds forward"), self.step_forward
        )
        self.time_label = QLabel("")
        self.time_label.setObjectName("soundTime")
        self.now_label = QLabel("")
        self.now_label.setObjectName("soundNow")
        self.now_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in (self.back_button, self.play_button, self.forward_button, self.time_label):
            layout.addWidget(widget)
        layout.addWidget(self.now_label, 1)
        return bar

    def _button(self, name: str, text: str, tip: str, slot: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setToolTip(tip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Space plays; it never presses a button
        button.clicked.connect(slot)
        return button

    def _connect_strip(self, strip: Lane | Ruler) -> None:
        strip.sought.connect(self._drag)
        strip.dropped.connect(self._drop)

    def _set_player_enabled(self, enabled: bool) -> None:
        for button in (self.back_button, self.play_button, self.forward_button):
            button.setEnabled(enabled)

    # --- the group ---

    def show_group(self, group: GroupInfo | None) -> None:
        """Show ``group``, the centre first, stopped at its beginning."""
        self.pause()
        self.waveforms.cancel()  # those of the group shown before
        if group is not None:
            group = replace(group, members=tuple(centre_first(group.members)))
        self._clear_lanes()
        self.position = 0.0
        super().show_group(group)
        members = self.members()
        for index, member in enumerate(members):
            self._add_lane(index)
            text, warn = match_text(self.group.kind if self.group else "", member)
            self.panes[index].set_role(text, warn=warn)
        self._show_covers(members)
        self._place()
        self._mark_current()
        self._show_notes()
        self._fit_panes()
        self.sound_note.hide()
        if self.isVisible():
            self._request_waves()

    def _show_covers(self, members: tuple[MemberInfo, ...]) -> None:
        """Small covers when a file has one; no room is given to pictures otherwise."""
        some = any(member.has_cover for member in members)
        for pane, member in zip(self.panes, members, strict=True):
            pane.picture.setMinimumSize(COVER_SIDE, COVER_SIDE)
            pane.stack.setFixedHeight(COVER_SIDE)
            pane.stack.setVisible(some)
            if not member.has_cover:
                pane.show_message(tr("No cover"))

    def _fit_panes(self) -> None:
        """Give the panes the height of their texts, and the rest to the waveforms."""
        if not self.panes:
            return
        room = self.scroll_area.width() - 2 * self.scroll_area.frameWidth()
        width = max(PANE_MIN_WIDTH, room // len(self.panes))
        height = max(pane.heightForWidth(width) for pane in self.panes)
        if width * len(self.panes) > room:
            height += self.scroll_area.horizontalScrollBar().sizeHint().height()
        self.scroll_area.setFixedHeight(height + 2 * self.scroll_area.frameWidth())

    def _add_lane(self, index: int) -> None:
        caption, lane = Caption(), Lane()
        caption.clicked.connect(partial(self.set_current, index))
        self._connect_strip(lane)
        lane.show_wave(None, tr("Reading the sound…"))
        self.captions.append(caption)
        self.lanes.append(lane)
        at = self._tracks.indexOf(self.ruler)
        self._tracks.insertWidget(at, caption)
        self._tracks.insertWidget(at + 1, lane)

    def _clear_lanes(self) -> None:
        for widget in (*self.captions, *self.lanes):
            self._tracks.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self.captions, self.lanes, self.placed = [], [], []

    def update_decisions(self, group: GroupInfo) -> None:
        super().update_decisions(group)
        self._show_notes()
        self._fit_panes()  # a reason came or went

    def set_current(self, index: int) -> None:
        """Choose file ``index``. While playing, the sound switches to it at this moment."""
        before = self.current_index
        super().set_current(index)
        if self.current_index == before or not self.lanes:
            return  # the first call comes before the lanes
        self._mark_current()
        self.track_area.ensureWidgetVisible(self.lanes[index], 0, 0)
        if self.playing:
            self._start()

    def _mark_current(self) -> None:
        for index, lane in enumerate(self.lanes):
            lane.set_current(index == self.current_index)
        self._show_captions()

    # --- texts ---

    def _show_captions(self) -> None:
        for index, member in enumerate(self.members()):
            wave = self.waveforms.cached(member.path)
            # Isolated, so that an Arabic name does not turn an English line around.
            parts = [f"{index + 1}", isolate(member.path.name)]
            if wave is not None:
                parts.append(level_text(wave))
            caption = self.captions[index]
            caption.setText(" · ".join(parts))
            font = caption.font()
            font.setBold(index == self.current_index)
            caption.setFont(font)
        current = self.current_index
        if 0 <= current < len(self.members()):
            name = self.members()[current].path.name
            self.now_label.setText(tr("File {number}: {name}", number=current + 1, name=name))
        else:
            self.now_label.setText("")

    def _show_notes(self) -> None:
        """What is left for a person to judge by ear, right beside the player."""
        kind = "" if self.group is None else self.group.kind
        lines = [
            tr(
                "File {number}, {name}: {reason}",
                number=index + 1,
                name=member.path.name,
                reason=reason,
            )
            for index, member in enumerate(self.members())
            if (reason := open_question(kind, member)) is not None
        ]
        self.listen_note.setText("\n".join(lines))
        self.listen_note.setVisible(bool(lines))
        waves = [self.waveforms.cached(member.path) for member in self.members()]
        levels = [level for w in waves if w is not None and (level := peak_level(w)) is not None]
        uneven = len(levels) > 1 and max(levels) - min(levels) >= LOUDER_DB
        self.loudness_note.setText(
            tr("These files are not equally loud. The louder one can seem to sound better.")
            if uneven
            else ""
        )
        self.loudness_note.setVisible(uneven)

    # --- the waveforms ---

    def _request_waves(self) -> None:
        for index, member in enumerate(self.members()):
            error = self.waveforms.error(member.path)
            if self.waveforms.cached(member.path) is not None:
                self._show_wave(index)
            elif error is not None:
                self._show_wave_error(index, error)
            else:
                self.waveforms.request(member.path)

    def _wave_loaded(self, key: object, _waveform: object) -> None:
        for index in self._shown_at(key):
            self._show_wave(index)

    def _wave_failed(self, key: object, message: str) -> None:
        for index in self._shown_at(key):
            self._show_wave_error(index, message)

    def _shown_at(self, key: object) -> list[int]:
        return [i for i, m in enumerate(self.members()) if self.waveforms.key(m.path) == key]

    def _show_wave(self, index: int) -> None:
        self.lanes[index].show_wave(self.waveforms.cached(self.members()[index].path))
        self._place()  # its length as decoded is better than the length it claims
        self._show_captions()
        self._show_notes()

    def _show_wave_error(self, index: int, message: str) -> None:
        self.lanes[index].show_wave(
            None, tr("The waveform cannot be shown: {reason}", reason=message)
        )

    # --- the timeline ---

    def _duration(self, index: int, member: MemberInfo) -> float | None:
        wave = self.waveforms.cached(member.path)
        if wave is not None:
            return wave.duration
        found = self.details[index] if index < len(self.details) else None
        return member.duration if found is None else found.duration

    def _place(self) -> None:
        members = self.members()
        durations = [self._duration(index, member) for index, member in enumerate(members)]
        self.placed = place(members, durations)
        self.length = timeline_length(self.placed)
        for lane, placed in zip(self.lanes, self.placed, strict=True):
            lane.set_placed(placed, self.length)
        self.ruler.set_length(self.length)
        self._set_player_enabled(self.length > 0)
        self._show_position(self.position)

    def _details_read(self, generation: int, result: object) -> None:
        super()._details_read(generation, result)
        if generation == self._generation and self.lanes:
            self._place()  # a length the group did not carry

    def _show_position(self, position: float) -> None:
        self.position = min(max(0.0, position), self.length)
        for lane in self.lanes:
            lane.set_position(self.position)
        self.time_label.setText(f"{clock(self.position)} / {clock(self.length)}")

    def seek(self, position: float) -> None:
        """Move to ``position`` seconds of the shared timeline; playing goes on from there."""
        self._show_position(position)
        if self.playing:
            self._start()

    def step_back(self) -> None:
        self.seek(self.position - STEP)

    def step_forward(self) -> None:
        self.seek(self.position + STEP)

    def _drag(self, position: float) -> None:
        if self.playing:
            self._dragged = True
            self._silence()
        self._show_position(position)

    def _drop(self) -> None:
        if self._dragged:
            self._dragged = False
            self.play()

    # --- playing ---

    @property
    def playing(self) -> bool:
        return self._run is not None

    def play(self) -> None:
        """Play the current file from the position; from the beginning once at the end."""
        if self.length <= 0 or not 0 <= self.current_index < len(self.placed):
            return
        if self.position >= self.length - 0.05:
            self._show_position(0.0)
        self._start()
        self.play_button.setText(tr("Pause"))
        self.playing_changed.emit(True)

    def pause(self) -> None:
        self._dragged = False
        was_playing = self.playing
        self._silence()
        if was_playing:
            self.play_button.setText(tr("Play"))
            self.playing_changed.emit(False)

    def toggle_play(self) -> None:
        if self.playing:
            self.pause()
        else:
            self.play()

    def _start(self) -> None:
        """Play from the position, whatever played before."""
        self._part = self._part_from(self.position)
        self._played_from = self.position
        self._run = self.player.play(self._part)
        self._timer.start()

    def _part_from(self, position: float) -> Part:
        """The current file from this moment on, with silence where it has no sound yet or no
        more, so that the position runs over the whole timeline whichever file is heard."""
        index = self.current_index
        placed, path = self.placed[index], self.members()[index].path
        total = self.length - position
        if placed.duration is not None and position >= placed.end:
            return Part(path, at=0.0, lead=total, total=total)
        own = position - placed.start
        return Part(path, at=max(0.0, own), lead=max(0.0, -own), total=total)

    def _silence(self) -> None:
        self._timer.stop()
        self._run = None
        self.player.stop()

    def _look(self) -> None:
        """See how far the sound is, and whether it ended or failed."""
        run = self._run
        if run is None:
            return
        self._show_position(self._played_from + run.played)
        if run.problem is not None:
            self._say(silence_text(run.problem.kind))
        if run.over.is_set():
            if run.error is not None:
                reason = describe_error(run.error)
                self._say(tr("This file cannot be played: {reason}", reason=reason))
            elif run.finished and self._part is not None:
                self._show_position(self._played_from + self._part.total)
            self.pause()
        elif run.problem is None:
            self.sound_note.hide()

    def _say(self, text: str) -> None:
        self.sound_note.setText(text)
        self.sound_note.show()

    # --- coming and going ---

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_panes()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._fit_panes()
        self._request_waves()

    def let_go(self) -> None:
        """No sound, no decoder and, a moment later, no file held open."""
        self.pause()
        self.waveforms.cancel()

    def hideEvent(self, event: QHideEvent) -> None:
        self.let_go()  # nobody looks or listens
        super().hideEvent(event)
