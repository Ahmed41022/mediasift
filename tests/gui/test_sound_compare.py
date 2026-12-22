"""The A/B player: one timeline for every file, switching at the same moment, letting go.

Nothing is heard: the output is a fake whose time the test moves on (``sound_support``). The
sound is made up too, each block saying which file and which moment it is, except where real
files are what is tested.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable, Generator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from mediasift import api
from mediasift.api import (
    AUDIO_TAGS,
    DONE,
    SIMILAR_AUDIO,
    GroupInfo,
    JobCancelled,
    Library,
    MemberInfo,
    ReaderError,
    Waveform,
)
from mediasift.core import ffmpeg
from mediasift.gui import i18n, sound
from mediasift.gui.compare.audio import AudioCompareView, level_text
from mediasift.gui.compare.waves import Placed, columns, place, tick_step, timeline_length
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.review import ReviewPage
from mediasift.gui.sound import Player, wait_for_sounds
from mediasift.gui.waveforms import WaveformLoader
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import make_page, open_worker, press, stored
from tests.gui.sound_support import FakeOutput, FakeSource, moments
from tests.media.sound_library import CUT, FULL, TRIMMED
from tests.media.video import requires_ffmpeg

WHEN = datetime(2024, 1, 1, tzinfo=UTC)
LENGTHS = {"centre.mp3": 10.0, "late.mp3": 12.0, "early.mp3": 8.0}


def member(file_id: int, name: str, **kw: Any) -> MemberInfo:
    path = Path("sounds") / name
    return MemberInfo(file_id, path, 1000, WHEN, "audio", 1, duration=LENGTHS.get(name, 10.0), **kw)


def three(**late: Any) -> GroupInfo:
    """The centre stored last; a file with 2 s before it, and one without its first 1.5 s."""
    return GroupInfo(
        1,
        SIMILAR_AUDIO,
        1000,
        2000,
        (
            member(2, "late.mp3", match_note="the same recording", offset=2.0, **late),
            member(3, "early.mp3", match_note="the same recording", offset=-1.5),
            member(1, "centre.mp3", centre=True, match_note="the recording the others …"),
        ),
    )


class FakeWaves:
    """A waveform source that can hold its answers back, and sees being cancelled."""

    def __init__(self, loud: dict[str, float] | None = None) -> None:
        self.loud = loud or {}
        self.asked: list[str] = []
        self.cancelled: list[str] = []
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, path: Path, points: int, *, cancelled: Callable[[], bool]) -> Waveform:
        self.asked.append(path.name)
        until = time.monotonic() + WAIT_MS / 1000
        while not self.gate.wait(0.005):
            if cancelled():
                self.cancelled.append(path.name)
                raise JobCancelled("not wanted")
            assert time.monotonic() < until
        if path.name == "broken.mp3":
            raise ReaderError("no sound in it", kind="invalid")
        loud = self.loud.get(path.name, 0.5)
        return Waveform(LENGTHS.get(path.name, 10.0), ((-loud, loud),) * points)


@pytest.fixture
def empty_worker(qtbot: QtBot, tmp_path: Path) -> Iterator[LibraryWorker]:
    """A worker on an empty library: the details of made-up files are simply not found."""
    made = LibraryWorker.for_path(tmp_path / "library")
    with qtbot.waitSignal(made.opened, timeout=WAIT_MS):
        made.start()
    yield made
    assert made.close()


@pytest.fixture
def waves() -> Iterator[FakeWaves]:
    fake = FakeWaves()
    yield fake
    fake.gate.set()


@pytest.fixture
def source() -> FakeSource:
    return FakeSource(LENGTHS)


@pytest.fixture
def view(
    qtbot: QtBot, empty_worker: LibraryWorker, waves: FakeWaves, source: FakeSource
) -> AudioCompareView:
    made = AudioCompareView(
        empty_worker,
        player=Player(source=source),
        waveforms=WaveformLoader(source=waves),
    )
    qtbot.addWidget(made)
    made.resize(900, 800)
    made.show()
    return made


def shown(qtbot: QtBot, view: AudioCompareView, group: GroupInfo) -> None:
    view.show_group(group)
    qtbot.waitUntil(lambda: all(lane.waveform for lane in view.lanes), timeout=WAIT_MS)


# --- the timeline, without a window ---


def test_the_same_moment_of_the_recording_is_at_the_same_place() -> None:
    members = [three().members[2], *three().members[:2]]
    placed = place(members, [10.0, 12.0, 8.0])
    assert placed == [Placed(2.0, 10.0), Placed(0.0, 12.0), Placed(3.5, 8.0)]
    assert timeline_length(placed) == 12.0
    # Second 4 of the centre is second 6 of the late file and second 2.5 of the early one.
    assert {p.start + own for p, own in zip(placed, (4.0, 6.0, 2.5), strict=True)} == {6.0}


def test_a_file_is_placed_to_the_millisecond() -> None:
    members = [member(1, "centre.mp3", centre=True), member(2, "late.mp3", offset=1.337)]
    assert [p.start for p in place(members, [10.0, 12.0])] == [1.337, 0.0]


def test_unknown_lengths_do_not_break_the_timeline() -> None:
    assert timeline_length(place([member(1, "a.mp3")], [None])) == 0.0
    assert timeline_length([]) == 0.0


def test_every_pixel_of_a_waveform_shows_the_loudest_it_stands_for() -> None:
    peaks = [(-0.1, 0.1)] * 1000
    peaks[503] = (-0.9, 0.8)
    drawn = columns(peaks, 20.0, 100.0)
    assert len(drawn) == 100 and drawn[0] == (20.0, -0.1, 0.1)
    assert [x for x, low, _ in drawn if low == -0.9] == [70.0]
    assert len(columns(peaks[:3], 0.0, 10.0)) == 10 and columns((), 0.0, 10.0) == []


def test_the_times_on_the_ruler_have_room() -> None:
    assert tick_step(12, 700) == 2 and tick_step(3600, 700) == 600 and tick_step(1e9, 1) == 14400


def test_the_level_is_in_decibels() -> None:
    assert level_text(Waveform(1, ((-0.5, 0.25),))) == "peak -6.0 dB"
    assert level_text(Waveform(1, ((-1.0, 0.9),))) == "peak 0.0 dB"
    assert level_text(Waveform(1, ((0.0, 0.0),))) == "silent"


# --- playing and switching ---


def test_switching_goes_on_at_the_same_moment_of_the_recording(
    qtbot: QtBot,
    view: AudioCompareView,
    source: FakeSource,
    no_sound_device: list[FakeOutput],
) -> None:
    shown(qtbot, view, three())
    assert [m.path.name for m in view.members()] == ["centre.mp3", "late.mp3", "early.mp3"]
    view.seek(5.0)  # second 3 of the centre
    view.play()
    qtbot.waitUntil(lambda: source.opened == [("centre.mp3", 3.0)], timeout=WAIT_MS)
    first = no_sound_device[0]
    qtbot.waitUntil(lambda: first.written >= 1.0 or first.written >= first.room, timeout=WAIT_MS)
    first.heard = 0.3
    qtbot.waitUntil(lambda: view.position == pytest.approx(5.3), timeout=WAIT_MS)
    view.set_current(1)
    assert view.playing
    qtbot.waitUntil(lambda: len(source.opened) == 2, timeout=WAIT_MS)
    assert source.opened[1] == ("late.mp3", pytest.approx(5.3))  # not 3.3
    qtbot.waitUntil(lambda: first.cuts == 1 and first.written >= 0.6, timeout=WAIT_MS)
    assert moments(first.data)[:5] == [(1, 30), (1, 31), (1, 32), (2, 53), (2, 54)]
    assert view.position == pytest.approx(5.3) and first.stopped == 0
    view.set_current(2)
    qtbot.waitUntil(lambda: len(source.opened) == 3, timeout=WAIT_MS)
    assert source.opened[2] == ("early.mp3", pytest.approx(1.8))
    view.pause()
    assert view.position == pytest.approx(5.3) and not view.playing


def test_a_file_that_starts_later_is_silent_until_then(
    qtbot: QtBot, view: AudioCompareView, no_sound_device: list[FakeOutput]
) -> None:
    shown(qtbot, view, three())
    view.set_current(2)  # starts at 3.5
    view.seek(3.2)
    view.play()
    output = lambda: no_sound_device[-1]  # noqa: E731
    qtbot.waitUntil(lambda: bool(no_sound_device) and output().written >= 0.4, timeout=WAIT_MS)
    assert moments(output().data)[:4] == [(0, 0), (0, 0), (0, 0), (3, 0)]
    view.seek(11.8)  # after its end at 11.5: silence to the end, and the position runs on
    qtbot.waitUntil(lambda: len(no_sound_device) == 2, timeout=WAIT_MS)
    output().by_itself = True
    qtbot.waitUntil(lambda: not view.playing, timeout=WAIT_MS)
    assert view.position == pytest.approx(12.0) and set(output().data) == {0}
    view.play()  # at the end: from the beginning
    assert view.position == 0.0 and view.playing


def test_the_buttons_and_the_waveforms_move_the_position(
    qtbot: QtBot, view: AudioCompareView, no_sound_device: list[FakeOutput]
) -> None:
    shown(qtbot, view, three())
    lane = view.lanes[0]
    middle = QPoint(lane.width() // 2, 10)
    qtbot.mousePress(lane, Qt.MouseButton.LeftButton, pos=middle)
    qtbot.mouseRelease(lane, Qt.MouseButton.LeftButton, pos=middle)
    assert view.position == pytest.approx(6.0, abs=0.05) and not view.playing
    assert all(one.position == view.position for one in view.lanes)
    assert view.time_label.text() == "0:06 / 0:12"
    view.forward_button.click()
    assert view.position == pytest.approx(11.0, abs=0.05)
    view.back_button.click()
    view.play()
    qtbot.waitUntil(lambda: len(no_sound_device) == 1, timeout=WAIT_MS)
    qtbot.mousePress(lane, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    assert not view.playing  # quiet while the mouse drags
    qtbot.mouseRelease(lane, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    assert view.playing and view.position < 0.5
    view.pause()


def test_the_window_is_never_held_up_and_the_thread_is_not_qts(
    qtbot: QtBot, view: AudioCompareView, no_sound_device: list[FakeOutput]
) -> None:
    shown(qtbot, view, three())
    begun = time.monotonic()
    for _ in range(20):
        view.play()
        view.set_current((view.current_index + 1) % 3)
        view.pause()
    assert time.monotonic() - begun < 2.0
    assert wait_for_sounds() and len(no_sound_device) <= 40
    assert {name for made in no_sound_device for name in made.threads} == {"mediasift-sound"}


def test_a_line_says_why_nothing_is_heard(
    qtbot: QtBot, view: AudioCompareView, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sound, "default_output", lambda: FakeOutput(present=False))
    shown(qtbot, view, three())
    assert not view.sound_note.isVisible()
    view.play()
    qtbot.waitUntil(view.sound_note.isVisible, timeout=WAIT_MS)
    assert view.sound_note.text() == (
        "Nothing is heard: this computer has no sound output. The waveforms and the position "
        "still work."
    )
    qtbot.waitUntil(lambda: view.position > 0.1, timeout=WAIT_MS)  # by the clock
    assert view.playing
    view.pause()


def test_an_output_that_breaks_says_so_and_the_position_runs_on(
    qtbot: QtBot, view: AudioCompareView, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sound, "default_output", lambda: FakeOutput(fails="write"))
    shown(qtbot, view, three())
    view.play()
    qtbot.waitUntil(view.sound_note.isVisible, timeout=WAIT_MS)
    assert "the sound output does not work" in view.sound_note.text()
    qtbot.waitUntil(lambda: view.position > 0.3, timeout=WAIT_MS)
    assert view.playing
    view.pause()
    assert view.play_button.text() == "Play"


def test_a_file_that_cannot_be_decoded_stops_the_play_and_says_why(
    qtbot: QtBot, view: AudioCompareView
) -> None:
    def broken(*_: object) -> Generator[bytes, None, None]:
        raise ReaderError("no sound in it", kind="invalid")
        yield b""

    shown(qtbot, view, three())
    view.player = Player(source=broken)
    view.seek(3.0)
    view.play()
    qtbot.waitUntil(lambda: not view.playing, timeout=WAIT_MS)
    assert view.sound_note.text() == "This file cannot be played: no sound in it"
    assert view.play_button.text() == "Play"


def test_switching_to_a_file_that_cannot_be_decoded_stops_and_says_why(
    qtbot: QtBot, view: AudioCompareView, no_sound_device: list[FakeOutput]
) -> None:
    good = FakeSource(LENGTHS)

    def source(path: Path, *rest: Any) -> Generator[bytes, None, None]:
        if path.name == "late.mp3":
            raise ReaderError("no sound in it", kind="invalid")
        yield from good(path, *rest)

    shown(qtbot, view, three())
    view.player = Player(source=source)
    view.seek(3.0)
    view.play()
    qtbot.waitUntil(lambda: bool(no_sound_device) and no_sound_device[0].written > 0)
    view.set_current(1)
    qtbot.waitUntil(lambda: not view.playing, timeout=WAIT_MS)
    assert view.sound_note.text() == "This file cannot be played: no sound in it"
    assert wait_for_sounds() and good.closed == 1 and no_sound_device[0].stopped == 1


# --- notes ---


def test_what_must_be_listened_to_is_said_beside_the_player_until_it_is_decided(
    qtbot: QtBot, view: AudioCompareView
) -> None:
    reason = "nearly the same sound: listen before deciding"
    shown(qtbot, view, three(decision="undecided", decided_by="auto", reason=reason))
    assert view.listen_note.isVisible()
    assert view.listen_note.text() == f"File 2, late.mp3: {reason}"
    view.update_decisions(three(decision="keep", decided_by="user", reason=""))
    assert not view.listen_note.isVisible()


def test_uneven_loudness_is_pointed_out(
    qtbot: QtBot, view: AudioCompareView, waves: FakeWaves
) -> None:
    waves.loud = {"late.mp3": 0.9}
    shown(qtbot, view, three())
    assert view.loudness_note.isVisible()
    assert "peak -6.0 dB" in view.captions[0].text() and "peak -0.9 dB" in view.captions[1].text()
    waves.loud = {}
    view.waveforms.forget()
    shown(qtbot, view, three())
    assert not view.loudness_note.isVisible()


def test_a_waveform_that_cannot_be_made_says_why_and_the_others_are_shown(
    qtbot: QtBot, view: AudioCompareView
) -> None:
    group = GroupInfo(
        5, AUDIO_TAGS, 1, 1, (member(1, "centre.mp3", centre=True), member(2, "broken.mp3"))
    )
    view.show_group(group)
    qtbot.waitUntil(
        lambda: view.lanes[0].waveform is not None and "no sound in it" in view.lanes[1].text,
        timeout=WAIT_MS,
    )


# --- letting go ---


def test_hiding_the_view_stops_the_sound_and_the_decoding(
    qtbot: QtBot,
    view: AudioCompareView,
    waves: FakeWaves,
    source: FakeSource,
    no_sound_device: list[FakeOutput],
) -> None:
    waves.gate.clear()
    view.show_group(three())
    view.seek(3.0)  # where the centre has sound
    view.play()
    qtbot.waitUntil(lambda: len(waves.asked) > 0 and len(source.opened) == 1, timeout=WAIT_MS)
    view.hide()
    assert not view.playing and wait_for_sounds()
    assert source.closed == 1 and no_sound_device[0].stopped == 1
    assert view.waveforms.wait() and sorted(waves.cancelled) == sorted(waves.asked)
    waves.gate.set()
    view.show()  # what was cancelled is asked for again
    qtbot.waitUntil(lambda: all(lane.waveform for lane in view.lanes), timeout=WAIT_MS)


def test_another_group_and_no_group_stop_the_sound(
    qtbot: QtBot, view: AudioCompareView, source: FakeSource
) -> None:
    for following in (three(), None):
        shown(qtbot, view, three())
        view.seek(3.0)
        view.play()
        qtbot.waitUntil(lambda: source.closed < len(source.opened), timeout=WAIT_MS)
        view.show_group(following)
        assert not view.playing and view.position == 0.0 and wait_for_sounds()
        assert source.closed == len(source.opened)
    assert view.length == 0.0 and not view.play_button.isEnabled()
    view.play()
    assert not view.playing


# --- on real files ---


@pytest.fixture(scope="module")
def trimmed(sound_source: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The two files of ``Trimmed``, searched and suggested; tests use copies."""
    base = tmp_path_factory.mktemp("trimmed")
    shutil.copytree(sound_source / "Trimmed", base / "media")
    return base


@pytest.fixture
def page(qtbot: QtBot, trimmed: Path, tmp_path: Path) -> Iterator[ReviewPage]:
    ffmpeg.configure()
    media = shutil.copytree(trimmed / "media", tmp_path / "media")
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        library.scan()
        library.find_audio()
        library.suggest(SIMILAR_AUDIO)
    worker = open_worker(tmp_path / "library")
    yield make_page(qtbot, worker, SIMILAR_AUDIO)
    assert worker.close()


def _compare(page: ReviewPage) -> AudioCompareView:
    assert isinstance(page.compare, AudioCompareView)
    return page.compare


def _samples(path: Path, start: float, seconds: float) -> np.ndarray[Any, np.dtype[np.float64]]:
    blocks = api.open_pcm(path, start, 8000, 1)
    data = b""
    while len(data) < seconds * 16000:
        data += next(blocks)
    blocks.close()
    return np.frombuffer(data, "<i2")[: int(seconds * 8000)].astype(np.float64)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_the_same_place_is_the_same_sound_in_two_real_files(qtbot: QtBot, page: ReviewPage) -> None:
    """The copy lacks its first 1.2 s: heard at one position, the two files must agree."""
    view = _compare(page)
    names = [m.path.name for m in view.members()]
    placed = dict(zip(names, view.placed, strict=True))
    full, cut = Path(FULL).name, Path(TRIMMED).name
    assert placed[cut].start - placed[full].start == pytest.approx(CUT, abs=0.03)
    paths = {m.path.name: m.path for m in view.members()}
    one = _samples(paths[full], 5.0 - placed[full].start, 2.0)
    slack = 800  # a tenth of a second at 8 kHz: the note's precision, and the codec's delay
    other = _samples(paths[cut], 5.0 - placed[cut].start, 2.0)[slack:-slack]
    likeness = [
        float(np.corrcoef(one[at : at + other.size], other)[0, 1]) for at in range(2 * slack)
    ]
    assert max(likeness) > 0.8


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_keys_play_switch_and_decide(
    qtbot: QtBot, page: ReviewPage, no_sound_device: list[FakeOutput]
) -> None:
    view = _compare(page)
    group = view.group
    assert group is not None and view.current_index == 0
    press(qtbot, page, Qt.Key.Key_Space, wait=False)
    assert view.playing and page.groups.current_group() is not None
    press(qtbot, page, Qt.Key.Key_2, wait=False)
    assert view.current_index == 1 and view.playing
    qtbot.waitUntil(lambda: view._run is not None and view._run.channel.heard is view._run)
    press(qtbot, page, Qt.Key.Key_Left, wait=False)
    assert view.current_index == 0 and view.playing
    press(qtbot, page, Qt.Key.Key_9, wait=False)  # there is no ninth file
    assert view.current_index == 0
    press(qtbot, page, Qt.Key.Key_K)  # deciding does not stop the sound
    assert view.playing
    after = stored(qtbot, page.worker, group.id)
    assert {m.decision for m in after.members} == {"keep", "remove"}
    press(qtbot, page, Qt.Key.Key_Space, wait=False)
    assert not view.playing and len(no_sound_device) == 1  # the output was kept open


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_file_being_played_can_be_removed(
    qtbot: QtBot, page: ReviewPage, no_sound_device: list[FakeOutput]
) -> None:
    """Windows refuses to move a file that a decoder still has open."""
    view = _compare(page)
    press(qtbot, page, Qt.Key.Key_K)
    victim = view.members()[1].path
    view.set_current(1)
    view.play()
    qtbot.waitUntil(lambda: bool(no_sound_device), timeout=WAIT_MS)
    qtbot.waitUntil(lambda: no_sound_device[0].written > 0, timeout=WAIT_MS)
    page.confirm = lambda *_: True
    qtbot.waitUntil(page.can_apply, timeout=WAIT_MS)
    page.open_preview()
    assert not view.playing
    qtbot.waitUntil(lambda: page.confirm_button.isEnabled(), timeout=WAIT_MS)
    with qtbot.waitSignal(page.applied, timeout=WAIT_MS) as applied:
        page.confirm_apply()
    assert applied.args is not None
    [result] = applied.args[0].results
    assert result.state == DONE and not victim.exists()


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_closing_the_window_and_changing_page_stop_the_sound(
    qtbot: QtBot, page: ReviewPage, no_sound_device: list[FakeOutput]
) -> None:
    window = MainWindow(page.worker)
    qtbot.addWidget(window)
    window.resize(1300, 850)
    window.show()
    window.show_page(SIMILAR_AUDIO)
    view = _compare(window.reviews[SIMILAR_AUDIO])
    qtbot.waitUntil(lambda: view.length > 0, timeout=WAIT_MS)
    view.play()
    window.show_page(AUDIO_TAGS)
    assert not view.playing
    window.show_page(SIMILAR_AUDIO)
    qtbot.waitUntil(lambda: view.length > 0, timeout=WAIT_MS)
    view.play()
    qtbot.waitUntil(lambda: len(no_sound_device) == 2, timeout=WAIT_MS)
    window.close()
    assert not view.playing and not sound._running


@pytest.fixture
def arabic() -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.mark.usefixtures("arabic")
def test_in_arabic_time_still_runs_left_to_right(qtbot: QtBot, view: AudioCompareView) -> None:
    shown(qtbot, view, three())
    assert view.isRightToLeft()
    for strip in (*view.lanes, view.ruler):
        assert not strip.isRightToLeft() and strip.x_of(1.0) < strip.x_of(2.0)
    assert view.back_button.x() < view.play_button.x() < view.forward_button.x()
    assert view.panes[0].x() > view.panes[1].x()  # the files themselves go right to left
    assert i18n.strip_isolates(view.captions[0].text()).endswith("-6.0 ديسيبل")
