"""The video compare view: one timeline for every pane, clip offsets, late frames, playing.

Frames come from a fake frame source that records the times asked for (and can hold them
back), so what is checked is which moment each pane asks for and shows, never pixels. The
last test asks real ffmpeg whether two copies give the same moment for the same time.
"""

from __future__ import annotations

import gc
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from mediasift import api
from mediasift.api import SIMILAR_VIDEO, VIDEO_CLIP, GroupInfo, ImageData, MemberInfo
from mediasift.core import ffmpeg
from mediasift.gui import i18n
from mediasift.gui.compare.video import (
    END_MARGIN,
    PLAY_FPS,
    STEP,
    Track,
    VideoCompareView,
    start_position,
    timeline_length,
    tracks_for,
)
from mediasift.gui.main_window import use_language
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.media.ffmpeg_util import run_ffmpeg
from tests.media.video import requires_ffmpeg, scene_video

WHEN = datetime(2024, 1, 1, tzinfo=UTC)


class FakeFrames:
    """A frame source that records ``(file name, seconds)`` and can hold every answer back."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, float]] = []
        self._lock = threading.Lock()
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, path: Path, at: float, max_side: int) -> ImageData:
        with self._lock:
            self.asked.append((path.name, round(at, 3)))
        if not self.gate.wait(WAIT_MS / 1000):
            raise api.ReaderError("the test never let the frame go", kind="timeout")
        return ImageData(4, 3, bytes(4 * 3 * 3))

    def times(self, name: str) -> list[float]:
        with self._lock:
            return [at for asked, at in self.asked if asked == name]


def member(
    file_id: int, name: str, duration: float | None, *, centre: bool = False, **kw: Any
) -> MemberInfo:
    path = Path("videos") / name
    return MemberInfo(file_id, path, 1000, WHEN, "video", 1, centre=centre, duration=duration, **kw)


def copies(*durations: float) -> GroupInfo:
    """Whole copies, the centre stored last (it is found by its mark, never by its place)."""
    members = [member(i + 1, f"copy{i}.mp4", d) for i, d in enumerate(durations[1:])]
    centre = member(99, "centre.mp4", durations[0], centre=True)
    return GroupInfo(1, SIMILAR_VIDEO, 1000, 2000, (*members, centre))


def clip_group() -> GroupInfo:
    """A 10 s video and a clip of it, 3 s to 7 s."""
    clip = member(2, "clip.mp4", 4.0, clip_range=(3.0, 7.0))
    return GroupInfo(2, VIDEO_CLIP, 1000, 1000, (clip, member(1, "long.mp4", 10.0, centre=True)))


@pytest.fixture
def empty_worker(qtbot: QtBot, tmp_path: Path) -> Iterator[LibraryWorker]:
    """A worker on an empty library: the details of made-up files are simply not found."""
    made = LibraryWorker.for_path(tmp_path / "library")
    with qtbot.waitSignal(made.opened, timeout=WAIT_MS):
        made.start()
    yield made
    assert made.close()


@pytest.fixture
def frames() -> Iterator[FakeFrames]:
    fake = FakeFrames()
    yield fake
    fake.gate.set()  # nothing waits for ever after a test


def make_view(qtbot: QtBot, worker: LibraryWorker, frames: FakeFrames) -> VideoCompareView:
    view = VideoCompareView(worker, frames=frames)
    qtbot.addWidget(view)
    view.resize(1100, 700)
    view.show()
    return view


def settled(qtbot: QtBot, view: VideoCompareView) -> None:
    qtbot.waitUntil(lambda: view.ready, timeout=WAIT_MS)


# --- the timeline, without a window ---


def test_tracks_place_a_clip_at_its_start_in_the_long_video() -> None:
    long, clip = Track(0.0, 10.0), Track(3.0, 4.0, clip=True)
    assert (long.time_at(5.0), clip.time_at(5.0)) == (5.0, 2.0)
    assert clip.time_at(2.9) is None and clip.time_at(7.1) is None
    assert clip.time_at(7.0) == pytest.approx(4.0 - END_MARGIN)  # its last frame, not past it
    assert long.time_at(12.0) == pytest.approx(10.0 - END_MARGIN)
    group = clip_group()
    tracks = tracks_for(group)
    assert tracks == [Track(3.0, 4.0, clip=True), Track(0.0, 10.0)]
    assert (timeline_length(tracks), start_position(tracks)) == (10.0, 3.0)
    unknown = GroupInfo(3, SIMILAR_VIDEO, 1, 1, (member(1, "a.mp4", None),))
    assert tracks_for(unknown, [6.5]) == [Track(0.0, 6.5)]
    assert timeline_length(tracks_for(unknown)) == 0.0


# --- moving on the timeline ---


def test_every_pane_shows_the_same_moment_and_the_centre_comes_first(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    view = make_view(qtbot, empty_worker, frames)
    view.show_group(copies(4.0, 4.0, 3.9))
    assert [m.path.name for m in view.members()] == ["centre.mp4", "copy0.mp4", "copy1.mp4"]
    assert view.panes[0].role.text() == "The video the others were compared with"
    assert view.length == 4.0 and view.position == 0.0
    settled(qtbot, view)
    view.timeline.setValue(2000)  # the slider, as a person drags it
    assert view.position == 2.0 and view.frame_times() == [2.0, 2.0, 2.0]
    settled(qtbot, view)
    assert view.shown_times() == [2.0, 2.0, 2.0]
    assert view.time_label.text() == "0:02 / 0:04"
    view.step_forward()
    assert view.frame_times() == [2.5, 2.5, 2.5]
    view.seek(10.0)  # past the end: the end, each video on its own last frame
    assert view.position == 4.0
    assert view.frame_times() == pytest.approx([3.9, 3.9, 3.8])
    view.step_back()
    assert view.position == 4.0 - STEP
    settled(qtbot, view)
    for name in ("centre.mp4", "copy0.mp4", "copy1.mp4"):
        assert frames.times(name)[:2] == [0.0, 2.0]


def test_a_clip_shows_its_own_time_beside_the_long_video(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    view = make_view(qtbot, empty_worker, frames)
    view.show_group(clip_group())
    assert [m.path.name for m in view.members()] == ["long.mp4", "clip.mp4"]
    assert view.timeline.marks == ((3.0, 7.0),)  # the clip's range on the long video's line
    assert view.position == 3.0 and view.frame_times() == [3.0, 0.0]  # opens on the clip
    assert view.panes[1].role.text() == "A clip: 0:03–0:07 of the full video"
    settled(qtbot, view)
    view.seek(5.5)
    assert view.frame_times() == [5.5, 2.5]
    settled(qtbot, view)
    assert view.shown_times() == [5.5, 2.5]
    view.seek(1.0)  # before the clip: the clip's pane says so and asks for nothing
    assert view.frame_times() == [1.0, None]
    assert view.panes[1].message_text.startswith("Not in this clip, which shows 0:03–0:07")
    settled(qtbot, view)
    assert view.shown_times() == [1.0, None]
    assert frames.times("clip.mp4") == [0.0, 2.5]


def test_a_late_frame_is_not_shown_and_one_frame_per_pane_is_on_its_way(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    view = make_view(qtbot, empty_worker, frames)
    shown: list[tuple[int, float]] = []
    view.frame_shown.connect(lambda index, at: shown.append((index, at)))
    frames.gate.clear()  # every frame is held back
    view.show_group(copies(30.0, 30.0))
    qtbot.waitUntil(lambda: len(frames.asked) == 2, timeout=WAIT_MS)
    for value in range(500, 20_000, 250):  # dragging the slider across, slowly
        view.timeline.setValue(value)
        qtbot.wait(1)
    assert sorted(frames.asked) == [("centre.mp4", 0.0), ("copy0.mp4", 0.0)]  # nothing piled up
    frames.gate.set()
    settled(qtbot, view)
    final = view.position
    assert final == pytest.approx(19.75) and view.shown_times() == [final, final]
    assert sorted(shown) == [(0, final), (1, final)]
    for name in ("centre.mp4", "copy0.mp4"):
        assert frames.times(name) == [0.0, final]  # the frame for 0 came late: never shown


def test_playing_advances_until_the_end_and_stops(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    view = make_view(qtbot, empty_worker, frames)
    view.show_group(copies(1.5, 1.5))
    settled(qtbot, view)
    seen: list[float] = []
    view.position_changed.connect(seen.append)
    with qtbot.waitSignal(view.playing_changed, timeout=WAIT_MS) as started:
        view.toggle_play()
    assert started.args == [True] and view.play_button.text() == "Pause"
    with qtbot.waitSignal(view.playing_changed, timeout=WAIT_MS) as stopped:
        pass
    assert stopped.args == [False] and not view.playing and view.play_button.text() == "Play"
    assert view.position == 1.5
    steps = [round(b - a, 3) for a, b in zip([0.0, *seen], seen, strict=False)]
    assert steps and all(step == pytest.approx(1 / PLAY_FPS) for step in steps)
    settled(qtbot, view)
    view.play()  # at the end, play starts again from the beginning
    assert view.playing and view.position == 0.0
    view.pause()
    assert not view.playing


def test_a_video_that_cannot_be_played_says_why_once(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    def broken(path: Path, at: float, max_side: int) -> ImageData:
        if path.name == "copy0.mp4":
            raise api.ReaderError("no", kind="corrupt")
        return frames(path, at, max_side)

    view = VideoCompareView(empty_worker, frames=broken)
    qtbot.addWidget(view)
    view.show()
    view.show_group(copies(4.0, 4.0))
    qtbot.waitUntil(lambda: view.panes[1].message_text != "", timeout=WAIT_MS)
    qtbot.waitUntil(
        lambda: view.panes[1].message_text.startswith("This video cannot be played"),
        timeout=WAIT_MS,
    )
    assert "damaged" in view.panes[1].message_text  # the reader's code, in words
    view.seek(2.0)
    settled(qtbot, view)
    assert view.frame_times() == [2.0, None] and view.shown_times() == [2.0, None]


def test_deleting_the_view_while_frames_decode_is_safe(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    from mediasift.gui import images

    frames.gate.clear()
    for _ in range(3):
        doomed = VideoCompareView(empty_worker, frames=frames)
        doomed.show_group(copies(4.0, 4.0, 4.0))
        doomed.seek(1.0)
        shiboken6.delete(doomed)
        del doomed
        gc.collect()
    frames.gate.set()
    survivor = make_view(qtbot, empty_worker, frames)
    survivor.show_group(copies(4.0, 4.0))
    settled(qtbot, survivor)
    assert survivor.shown_times() == [0.0, 0.0]
    qtbot.waitUntil(lambda: not images._pending, timeout=WAIT_MS)


@pytest.fixture
def arabic() -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.mark.usefixtures("arabic")
def test_in_arabic_the_window_is_right_to_left_but_time_runs_left_to_right(
    qtbot: QtBot, empty_worker: LibraryWorker, frames: FakeFrames
) -> None:
    window = QWidget()
    window.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    view = VideoCompareView(empty_worker, window, frames=frames)
    qtbot.addWidget(window)
    window.resize(1100, 700)
    view.resize(1100, 700)
    window.show()
    view.show_group(clip_group())
    assert view.isRightToLeft() and view.panes[0].isRightToLeft()
    timeline = view.timeline
    assert not timeline.isRightToLeft()
    assert timeline.x_of(1.0) < timeline.x_of(3.0) < timeline.x_of(7.0)
    back, play, forward = view.back_button, view.play_button, view.forward_button
    assert back.x() < play.x() < forward.x() < timeline.x()  # back is on the side of 0
    # The long video (the centre) is still the first pane: on the right, where Arabic starts.
    qtbot.waitUntil(lambda: view.panes[0].x() > view.panes[1].x(), timeout=WAIT_MS)
    assert view.time_label.text() == "\u20660:03\u2069 / \u20660:10\u2069"


# --- real ffmpeg: the same time is the same moment in two copies ---


@requires_ffmpeg
@pytest.mark.ffmpeg
def test_two_copies_asked_for_one_time_show_the_same_moment(tmp_path: Path) -> None:
    """The original has a key frame every second, the copy only at the start: a seek that
    stopped at the key frame before the time would show the first scene in the copy."""
    ffmpeg.configure()
    original = scene_video(tmp_path / "original.mp4", 3, duration=4.0)
    encode = ["-c:v", "libx264", "-preset", "ultrafast", "-g", "1000", "-sc_threshold", "0"]
    copy = run_ffmpeg(["-i", str(original), *encode, "-an"], tmp_path / "copy.mp4")

    def frame(path: Path, at: float) -> np.ndarray:
        image = api.load_video_frame(path, at, 160)
        return np.frombuffer(image.rgb, np.uint8).astype(np.int16)

    for at in (1.6, 2.6, 3.6):
        same = np.abs(frame(original, at) - frame(copy, at)).mean()
        other = np.abs(frame(original, at) - frame(copy, at - 1.0)).mean()
        assert same < 8 and other > 3 * same, (at, same, other)
