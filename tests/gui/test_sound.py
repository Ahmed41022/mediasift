"""Playing sound (``gui.sound``) without any: no test here opens a device or plays a tone."""

from __future__ import annotations

import ctypes
import stat
import sys
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mediasift.api import ReaderError
from mediasift.gui import sound
from mediasift.gui.sound import (
    BROKEN,
    NO_DEVICE,
    NO_PROGRAM,
    OutputMaker,
    Part,
    PcmSource,
    PipeOutput,
    Player,
    Run,
    SilentOutput,
    SoundError,
    WaveFormat,
    WaveHeader,
    WaveOut,
    WaveTime,
    wait_for_sounds,
)
from tests.gui.sound_support import (
    CHANNELS,
    FRAME,
    RATE,
    START_BITS,
    ExactSource,
    FakeOutput,
    FakeSource,
    Loudspeaker,
    moments,
)

BLOCK = bytes(RATE // 10 * FRAME)
SONG = Path("song.mp3")
REAL_PROGRAMS = sound._PROGRAMS  # before the fixture hides them


def until(true: Callable[[], bool], seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.002)


_players: list[Player] = []


def played_by(output: OutputMaker, source: PcmSource, part: Part) -> Run:
    """Play ``part`` with a player that is kept: one that is let go of stops."""
    _players.append(Player(output, source))
    return _players[-1].play(part)


@pytest.fixture(autouse=True)
def nothing_plays_on() -> Generator[None, None, None]:
    yield
    _players.clear()
    assert wait_for_sounds()


# --- the player -------------------------------------------------------------------------


def test_a_part_is_silence_then_the_file_then_silence() -> None:
    source = FakeSource({"song.mp3": 0.5})
    output = FakeOutput(by_itself=True)
    run = played_by(lambda: output, source, Part(SONG, at=0.2, lead=0.3, total=1.0))
    assert run.over.wait(10)
    assert moments(output.data) == [(0, 0)] * 3 + [(1, 2), (1, 3), (1, 4)] + [(0, 0)] * 4
    assert run.finished and run.played == pytest.approx(1.0, abs=0.02)
    assert source.opened == [("song.mp3", 0.2)] and source.closed == 1
    assert output.stopped == 1 and output.threads == {"mediasift-sound"}


def test_a_part_that_is_only_silence_opens_no_file() -> None:
    source, output = FakeSource({}), FakeOutput(by_itself=True)
    run = played_by(lambda: output, source, Part(SONG, at=0.0, lead=0.4, total=0.4))
    assert run.over.wait(10) and run.finished
    assert source.opened == [] and output.data == BLOCK * 4


def test_the_position_is_what_was_heard_not_what_was_written() -> None:
    output = FakeOutput()
    run = played_by(lambda: output, FakeSource({"song.mp3": 5}), Part(SONG, 0, 0, 5))
    until(lambda: output.written >= 0.4)
    assert run.played == 0.0
    output.heard = 0.25
    until(lambda: run.played == 0.25)
    assert not run.finished


def test_stopping_is_quick_and_frees_the_file() -> None:
    source, output = FakeSource({"song.mp3": 60}), FakeOutput()
    player = Player(lambda: output, source)
    run = player.play(Part(SONG, 0, 0, 60))
    until(lambda: output.written >= 0.4)
    asked = time.monotonic()
    player.stop()
    assert run.over.wait(5) and time.monotonic() - asked < 0.2
    assert source.closed == 1 and output.stopped == 1 and not run.finished
    player.stop()  # harmless


def test_playing_another_file_stops_the_first() -> None:
    source = FakeSource({"song.mp3": 60, "other.mp3": 60})
    outputs = [FakeOutput(), FakeOutput()]
    waiting = list(outputs)
    player = Player(lambda: waiting.pop(0), source)
    first = player.play(Part(SONG, 0, 0, 60))
    until(lambda: outputs[0].written > 0)
    second = player.play(Part(Path("other.mp3"), 7.0, 0, 50))
    assert first.over.wait(5) and not second.over.is_set()
    until(lambda: outputs[1].written > 0)
    assert moments(outputs[1].data)[0] == (2, 70)


def test_a_player_that_is_let_go_of_stops() -> None:
    output = FakeOutput()
    run = Player(lambda: output, FakeSource({"song.mp3": 60})).play(Part(SONG, 0, 0, 60))
    assert run.over.wait(5) and output.stopped == 1


@pytest.mark.parametrize(
    ("output", "kind"),
    [(FakeOutput(present=False), NO_DEVICE), (FakeOutput(fails="start"), BROKEN)],
)
def test_without_an_output_time_still_runs_and_the_reason_is_told(
    output: FakeOutput, kind: str
) -> None:
    run = played_by(lambda: output, FakeSource({"song.mp3": 0.3}), Part(SONG, 0, 0, 0.3))
    assert run.over.wait(10)
    assert run.finished and run.played == pytest.approx(0.3, abs=0.02)
    assert run.problem is not None and run.problem.kind == kind and run.error is None


class Unplugged(SilentOutput):
    """Takes four blocks at once, and is gone before any of them was heard."""

    taken = 0

    def write(self, block: bytes) -> bool:
        if self.taken == 4:
            raise SoundError(BROKEN, "unplugged")
        self.taken += 1
        return True


def test_sound_that_was_lost_with_the_output_still_counts() -> None:
    run = played_by(Unplugged, FakeSource({"song.mp3": 1}), Part(SONG, 0, 0, 1))
    assert run.over.wait(10) and run.finished and run.problem is not None
    assert run.played == pytest.approx(1, abs=0.1)  # where the decoder is, not half a second less


def test_an_output_that_breaks_is_told_and_the_position_runs_on() -> None:
    source, output = FakeSource({"song.mp3": 0.6}), FakeOutput(fails="write")
    run = played_by(lambda: output, source, Part(SONG, 0, 0, 0.6))
    assert run.over.wait(10) and run.finished and run.error is None
    assert run.played > 0.3
    assert run.problem is not None and run.problem.kind == BROKEN
    assert source.closed == 1 and output.stopped == 1


def test_an_output_on_which_nothing_moves_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sound, "STALL_SECONDS", 0.5)
    run = played_by(FakeOutput, FakeSource({"song.mp3": 1}), Part(SONG, 0, 0, 1))
    assert run.over.wait(10)
    assert run.problem is not None and "does not answer" in str(run.problem)


def test_a_file_that_cannot_be_decoded_is_told_apart_from_a_silent_output() -> None:
    def broken(*_: object) -> Generator[bytes, None, None]:
        raise ReaderError("no sound in it", kind="invalid")
        yield b""

    run = played_by(FakeOutput, broken, Part(SONG, 0, 0, 1))
    assert run.over.wait(10)
    assert isinstance(run.error, ReaderError) and run.problem is None


def test_waiting_for_the_files_stops_what_nobody_stopped() -> None:
    run = played_by(FakeOutput, FakeSource({"song.mp3": 60}), Part(SONG, 0, 0, 60))
    assert wait_for_sounds(5) and run.over.is_set()


# --- switching ---------------------------------------------------------------------------

LENGTHS = {"one.mp3": 9.0, "two.mp3": 9.0, "short.mp3": 1.5}
STARTS = {"two.mp3": 0.337}
"""``two.mp3`` lacks the first 0.337 s of the recording."""


def part_of(name: str, position: float, total: float = 9.0) -> Part:
    """What the view asks for: this file from a moment of the recording on."""
    own = position - STARTS.get(name, 0.0)
    return Part(Path(name), max(0.0, own), max(0.0, -own), total - position, begin=position)


class Listening:
    """A player on a ``Loudspeaker``, and checks of what was heard."""

    def __init__(self, delay: float = 0.0, breaks_at_cut: bool = False) -> None:
        self.source = ExactSource(LENGTHS, STARTS, delay)
        self.made: list[Loudspeaker] = []

        def make() -> Loudspeaker:
            self.made.append(Loudspeaker(breaks_at_cut and not self.made))
            return self.made[-1]

        self.player = Player(make, self.source)
        _players.append(self.player)
        self.run = self.player.play(part_of("one.mp3", 0.5))
        self.seen: list[tuple[float, float]] = []  # (when, position)
        self.taken_over()
        self.seen.clear()  # the position waits for the very first sound, and for no other

    def listen(self, true: Callable[[], bool]) -> None:
        """Wait, and look at the position as the window does, only more often."""

        def look() -> bool:
            self.seen.append((time.monotonic(), self.run.position))
            return true()

        until(look)

    def listen_for(self, seconds: float) -> None:
        end = self.run.position + seconds
        self.listen(lambda: self.run.position >= end)

    def switch(self, name: str) -> None:
        self.run = self.player.switch(part_of(name, self.run.position))

    def taken_over(self) -> None:
        self.listen(lambda: self.run.channel.heard is self.run)

    def files(self) -> list[int]:
        """The files that were heard, in turn."""
        numbers = self.made[0].frames >> START_BITS
        return [int(numbers[0]), *(int(n) for n in numbers[1:][np.diff(numbers) != 0])]

    def check(self) -> None:
        """Every frame of the recording once and in order, without a gap; and the position
        went on with the clock: it neither jumped back nor stood still. A switch asked for
        between two frames may be one frame out (0.00002 s)."""
        [output] = self.made
        moments = (output.frames & ((1 << START_BITS) - 1)).astype(np.int64)
        out = moments - round(0.5 * RATE) - np.arange(moments.size)
        assert abs(out).max() <= output.cuts and out[0] == 0
        assert max(output.gaps, default=0.0) <= 0.02
        when, position = np.array(self.seen).T
        assert np.diff(position).min() >= 0
        assert np.ptp(position - when) < 0.1


@pytest.mark.parametrize("delay", [0.0, 0.3])
def test_a_switch_leaves_no_gap_and_no_moment_out(delay: float) -> None:
    """Also with a decoder that takes its time, and with files that begin at other moments."""
    listening = Listening(delay)
    listening.listen_for(0.25)
    for name in ("two.mp3", "one.mp3"):
        asked = time.monotonic()
        listening.switch(name)
        listening.taken_over()
        assert time.monotonic() - asked < delay + 0.2
        assert listening.run.skipped >= delay * 0.9  # the old one was heard meanwhile
        listening.listen_for(0.25)
    listening.player.stop()
    assert wait_for_sounds()
    assert listening.files() == [1, 2, 1]
    listening.check()
    assert listening.source.closed == 3 and listening.made[0].stopped == 1


def test_a_switch_where_the_other_file_has_ended() -> None:
    """The short file ends at 1.5 s; the other one goes on from where silence has got to."""
    listening = Listening()
    listening.listen_for(0.2)
    listening.switch("short.mp3")
    listening.taken_over()
    listening.listen(lambda: listening.run.position > 1.7)
    listening.switch("one.mp3")
    listening.taken_over()
    listening.listen_for(0.2)
    listening.player.stop()
    assert wait_for_sounds()
    assert listening.files() == [1, 3, 0, 1]
    [output] = listening.made
    assert max(output.gaps, default=0.0) <= 0.02
    frames, silent = output.frames, output.frames == 0
    heard = np.flatnonzero(~silent)
    moments = (frames & ((1 << START_BITS) - 1)).astype(np.int64)
    # Each frame that is not silence is where it belongs, before the silence and after it.
    assert abs(moments[heard] - heard - round(0.5 * RATE)).max() <= output.cuts


def test_switching_at_the_very_end_finishes() -> None:
    source = ExactSource({"one.mp3": 0.4, "two.mp3": 0.4}, delay=0.3)
    player = Player(Loudspeaker, source)
    _players.append(player)
    first = player.play(Part(Path("one.mp3"), 0, 0, 0.4))
    until(lambda: first.position > 0.2)
    second = player.switch(Part(Path("two.mp3"), 0.2, 0, 0.2, begin=0.2))
    assert second.over.wait(10) and first.over.wait(10)
    assert first.finished and second.finished and second.error is None
    assert second.position == pytest.approx(0.4, abs=0.02)


def test_quick_switching_ends_with_the_last_file_and_leaves_nothing_behind() -> None:
    before = threading.active_count()
    listening = Listening(delay=0.05)
    listening.listen_for(0.1)
    for name in ("two.mp3", "one.mp3", "short.mp3", "one.mp3", "two.mp3"):
        listening.switch(name)
        listening.listen_for(0.02)
    listening.taken_over()
    listening.listen_for(0.2)
    assert listening.source.closed == len(listening.source.opened) - 1  # but the one heard
    listening.player.stop()
    assert wait_for_sounds()
    assert listening.files() == [1, 2]
    listening.check()
    assert listening.source.closed == len(listening.source.opened)
    until(lambda: threading.active_count() <= before)


def test_stopping_during_a_switch_silences_the_old_one_at_once() -> None:
    listening = Listening(delay=0.3)
    listening.listen_for(0.1)
    first = listening.run
    listening.switch("two.mp3")
    asked = time.monotonic()
    listening.player.stop()
    assert first.over.wait(5) and time.monotonic() - asked < 0.15
    assert listening.made[0].stopped == 1
    assert wait_for_sounds() and listening.files() == [1]


def test_an_output_that_breaks_while_switching_is_told_and_nothing_is_lost() -> None:
    listening = Listening(breaks_at_cut=True)
    listening.listen_for(0.2)
    listening.switch("two.mp3")
    listening.taken_over()
    listening.listen_for(0.2)
    assert listening.run.problem is not None and listening.run.problem.kind == BROKEN
    assert listening.made[0].stopped == 1
    listening.switch("one.mp3")  # plugged in again: a switch tries the real output once more
    listening.taken_over()
    listening.listen_for(0.2)
    assert listening.run.problem is None and len(listening.made) == 2
    moment = int(listening.made[1].frames[0]) & ((1 << START_BITS) - 1)
    assert moment / RATE == pytest.approx(listening.run.part.begin, abs=0.05)
    assert np.diff([position for _, position in listening.seen]).min() >= 0


def test_a_file_that_cannot_be_decoded_ends_the_old_one_too() -> None:
    def source(path: Path, *rest: Any) -> Generator[bytes, None, None]:
        if path.name == "broken.mp3":
            raise ReaderError("no sound in it", kind="invalid")
        yield from FakeSource({"song.mp3": 60})(path, *rest)

    output = FakeOutput()
    player = Player(lambda: output, source)
    _players.append(player)
    first = player.play(Part(SONG, 0, 0, 60))
    until(lambda: output.written > 0)
    second = player.switch(Part(Path("broken.mp3"), 0, 0, 60))
    assert second.over.wait(5) and isinstance(second.error, ReaderError)
    assert first.over.wait(5) and output.stopped == 1 and first.error is None


def test_a_program_that_plays_keeps_what_it_was_given_when_cut() -> None:
    """It cannot give it back: the next sound comes after it, without a gap."""
    clock = Clock()
    output = PipeOutput(clock)
    output._count(BLOCK)
    clock.now += 0.15
    assert output.cut() == pytest.approx(0.1) and output.played_seconds() == pytest.approx(0.05)


# --- by the clock -----------------------------------------------------------------------


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def test_the_silent_output_takes_sound_as_fast_as_it_would_be_played() -> None:
    clock = Clock()
    output = SilentOutput(clock)
    output.start(RATE, CHANNELS)
    taken = 0
    while output.write(BLOCK):
        taken += 1
    assert taken == 4 and output.played_seconds() == 0.0
    clock.now += 0.25
    assert output.played_seconds() == pytest.approx(0.25)
    assert output.write(BLOCK)
    clock.now += 60  # the decoder was slow: time stands still at the end of what came
    assert output.played_seconds() == pytest.approx(0.5)
    assert output.write(BLOCK)
    clock.now += 0.05
    assert output.played_seconds() == pytest.approx(0.55)


# --- Windows ------------------------------------------------------------------------------


def test_the_structures_are_laid_out_as_windows_has_them() -> None:
    """From ``mmeapi.h`` and ``mmsystem.h``: a wrong layout would be a crash, not an error."""
    assert ctypes.sizeof(WaveFormat) == 18
    assert [getattr(WaveFormat, name).offset for name, _ in WaveFormat._fields_] == [
        0, 2, 4, 8, 12, 14, 16,
    ]  # fmt: skip
    wide = ctypes.sizeof(ctypes.c_void_p) == 8
    assert ctypes.sizeof(WaveHeader) == (48 if wide else 32)
    assert [getattr(WaveHeader, name).offset for name, _ in WaveHeader._fields_] == (
        [0, 8, 12, 16, 24, 28, 32, 40] if wide else [0, 4, 8, 12, 16, 20, 24, 28]
    )
    assert ctypes.sizeof(WaveTime) == 12 and WaveTime.value.offset == 4


@pytest.mark.skipif(sys.platform != "win32", reason="winmm is a part of Windows")
def test_every_function_used_is_in_winmm() -> None:
    """Loads the library and calls nothing, so no device is touched."""
    source = Path(sound.__file__).read_text(encoding="utf-8")
    winmm = ctypes.WinDLL("winmm")
    names = {word for word in source.replace('"', " ").split() if word.startswith("waveOut")}
    names = {name.strip("`,.:();") for name in names if name.strip("`,.:();").isalpha()} - {
        "waveOut"
    }
    assert len(names) == 8
    for name in names:
        assert getattr(winmm, name) is not None


class FakeWinmm:
    """Stands for ``winmm``: keeps the buffers, and marks them done when the test says so."""

    def __init__(self, devices: int = 1, *, refuse: str = "") -> None:
        self.devices, self.refuse = devices, refuse
        self.calls: list[str] = []
        self.format: Any = None
        self.queue: list[Any] = []
        self.data = b""
        self.position = 0
        self.unit: int | None = None

    def _answer(self, name: str) -> int:
        self.calls.append(name)
        return 11 if name == self.refuse else 0

    def waveOutGetNumDevs(self) -> int:
        return self.devices

    def waveOutOpen(self, handle: Any, device: int, form: Any, *rest: int) -> int:
        assert device == 0xFFFFFFFF and rest == (0, 0, 0)  # the default device, no callback
        found = form._obj
        self.format = {name: getattr(found, name) for name, _ in found._fields_}
        handle._obj.value = 77
        return self._answer("waveOutOpen")

    def waveOutPrepareHeader(self, handle: Any, header: Any, size: int) -> int:
        assert handle.value == 77 and size == ctypes.sizeof(WaveHeader)
        header._obj.flags |= 2
        return self._answer("waveOutPrepareHeader")

    def waveOutWrite(self, _handle: Any, header: Any, _size: int) -> int:
        assert header._obj.flags & 2, "written without being prepared"
        self.queue.append(header._obj)
        self.data += ctypes.string_at(header._obj.data, header._obj.length)
        return self._answer("waveOutWrite")

    def waveOutUnprepareHeader(self, _handle: Any, header: Any, _size: int) -> int:
        assert header._obj.flags & 1, "taken back while it is still played"
        return self._answer("waveOutUnprepareHeader")

    def waveOutGetPosition(self, _handle: Any, now: Any, size: int) -> int:
        assert size == 12
        now._obj.unit = self.unit or now._obj.unit
        now._obj.value = self.position
        return self._answer("waveOutGetPosition")

    def waveOutReset(self, _handle: Any) -> int:
        self.position = 0  # as its documentation says
        while self.queue:
            self.finish()
        return self._answer("waveOutReset")

    def waveOutClose(self, _handle: Any) -> int:
        return self._answer("waveOutClose")

    def finish(self) -> None:
        self.queue.pop(0).flags |= 1


def test_waveout_plays_16_bit_stereo_in_a_few_buffers() -> None:
    winmm = FakeWinmm()
    output = WaveOut(lambda: winmm)
    assert output.available() and winmm.calls == []  # nothing opened to find out
    output.start(RATE, CHANNELS)
    assert winmm.format == {
        "format": 1,
        "channels": 2,
        "rate": 44100,
        "bytes_per_second": 176400,
        "frame_bytes": 4,
        "bits": 16,
        "extra_bytes": 0,
    }
    blocks = [bytes([number]) * len(BLOCK) for number in range(1, 6)]
    assert [output.write(block) for block in blocks] == [True] * 4 + [False]
    winmm.finish()
    assert output.write(blocks[4])
    assert winmm.data == b"".join(blocks)
    winmm.position = len(BLOCK) + 1764
    assert output.played_seconds() == pytest.approx(0.11)
    while winmm.queue:
        winmm.finish()
    assert output.played_seconds() == pytest.approx(0.5)  # all of it, though the driver lags
    output.stop()
    assert winmm.calls[-1] == "waveOutClose" and winmm.calls.index("waveOutReset") > 0
    assert winmm.calls.count("waveOutUnprepareHeader") == 5  # each buffer once
    output.stop()
    assert winmm.calls.count("waveOutClose") == 1


def test_a_cut_throws_away_what_waits_and_the_device_stays_open() -> None:
    winmm = FakeWinmm()
    output = WaveOut(lambda: winmm)
    output.start(RATE, CHANNELS)
    for _ in range(3):
        assert output.write(BLOCK)
    winmm.finish()
    winmm.position = len(BLOCK) + 1764
    assert output.cut() == pytest.approx(0.11)
    assert winmm.queue == [] and winmm.calls.count("waveOutUnprepareHeader") == 3
    assert output.played_seconds() == pytest.approx(0.11)
    assert output.write(BLOCK) and len(winmm.queue) == 1  # nothing is before it
    winmm.position = 1764
    assert output.played_seconds() == pytest.approx(0.12)  # the count goes on
    assert output.cut() == pytest.approx(0.12)
    output.stop()
    assert winmm.calls.count("waveOutOpen") == winmm.calls.count("waveOutClose") == 1
    refusing = WaveOut(lambda: FakeWinmm(refuse="waveOutReset"))
    refusing.start(RATE, CHANNELS)
    with pytest.raises(SoundError):
        refusing.cut()
    refusing.stop()


@pytest.mark.parametrize(("unit", "value"), [(1, 500), (2, 22050), (4, 88200)])
def test_the_position_is_read_in_whatever_unit_windows_answers(unit: int, value: int) -> None:
    winmm = FakeWinmm()
    output = WaveOut(lambda: winmm)
    output.start(RATE, CHANNELS)
    winmm.unit, winmm.position = unit, value
    assert output.played_seconds() == 0.0 and output.write(BLOCK)
    assert output.played_seconds() == pytest.approx(0.5)
    output.stop()


def test_without_a_position_the_finished_buffers_are_counted() -> None:
    winmm = FakeWinmm(refuse="waveOutGetPosition")
    output = WaveOut(lambda: winmm)
    output.start(RATE, CHANNELS)
    assert output.write(BLOCK) and output.write(BLOCK)
    winmm.finish()
    assert output.played_seconds() == pytest.approx(0.1)
    output.stop()


def test_buffers_windows_does_not_give_back_are_never_freed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept: list[object] = []
    monkeypatch.setattr(sound, "_kept_for_ever", kept)
    winmm = FakeWinmm(refuse="waveOutUnprepareHeader")
    output = WaveOut(lambda: winmm)
    output.start(RATE, CHANNELS)
    assert output.write(BLOCK) and output.write(BLOCK)
    winmm.finish()
    output.played_seconds()  # takes the first one back
    output.stop()
    assert len(kept) == 2


@pytest.mark.parametrize("step", ["waveOutOpen", "waveOutPrepareHeader", "waveOutWrite"])
def test_a_refusal_of_windows_is_a_reason_not_a_crash(step: str) -> None:
    winmm = FakeWinmm(refuse=step)
    run = played_by(
        lambda: WaveOut(lambda: winmm), FakeSource({"song.mp3": 0.3}), Part(SONG, 0, 0, 0.3)
    )
    assert run.over.wait(10)
    assert run.problem is not None and step in str(run.problem)
    assert ("waveOutClose" in winmm.calls) == (step != "waveOutOpen")


def test_no_device_and_no_winmm() -> None:
    def missing() -> Any:
        raise OSError("not there")

    assert not WaveOut(lambda: FakeWinmm(devices=0)).available()
    assert not WaveOut(missing).available()
    with pytest.raises(SoundError):
        WaveOut(missing).start(RATE, CHANNELS)


# --- Linux --------------------------------------------------------------------------------


@pytest.fixture
def programs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sound, "_PROGRAMS", REAL_PROGRAMS)


@pytest.mark.usefixtures("programs")
def test_the_first_program_that_is_there_is_told_what_comes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def only(*names: str) -> PipeOutput:
        return PipeOutput(which=lambda name: f"/usr/bin/{name}" if name in names else None)

    monkeypatch.setattr(sound, "_takes_raw", lambda name, _path: name != "pw-play")
    assert only("pw-play", "paplay", "aplay").command(44100, 2)[:3] == [
        "/usr/bin/paplay",
        "--raw",
        "--format=s16le",
    ]
    assert only("aplay").command(44100, 2) == [
        "/usr/bin/aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", "44100", "-c", "2",
        "--buffer-time=100000", "-",
    ]  # fmt: skip
    monkeypatch.setattr(sound, "_takes_raw", lambda *_: True)
    assert only("pw-play", "aplay").command(44100, 2)[-1] == "-"
    assert not only().available()
    with pytest.raises(SoundError) as refused:
        only().command(44100, 2)
    assert refused.value.kind == NO_PROGRAM


def _program(folder: Path, body: str) -> str:
    """A stand-in for a program that plays: it writes what it gets into a file."""
    path = folder / "player"
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


KEEPS = """
import sys
with open(sys.argv[0] + ".pcm", "wb") as out:
    while block := sys.stdin.buffer.read1(65536):
        out.write(block)
        out.flush()
"""
linux = pytest.mark.skipif(sys.platform == "win32", reason="programs play the sound on Linux")


@linux
def test_the_program_gets_every_sample_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = _program(tmp_path, KEEPS)
    monkeypatch.setattr(sound, "_PROGRAMS", (("player", ("{rate}", "{channels}")),))
    source = FakeSource({"song.mp3": 0.6})
    run = played_by(
        lambda: PipeOutput(which=lambda _name: program), source, Part(SONG, 0, 0.1, 0.8)
    )
    assert run.over.wait(20) and run.finished and run.problem is None
    data = Path(program + ".pcm").read_bytes()
    assert moments(data) == [(0, 0)] + [(1, n) for n in range(6)] + [(0, 0)]


@linux
def test_a_switch_keeps_the_program_and_leaves_nothing_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = _program(tmp_path, KEEPS)
    monkeypatch.setattr(sound, "_PROGRAMS", (("player", ()),))
    source, made = ExactSource(LENGTHS, STARTS), []

    def make() -> PipeOutput:
        made.append(PipeOutput(which=lambda _name: program))
        return made[-1]

    player = Player(make, source)
    _players.append(player)
    first = player.play(part_of("one.mp3", 0.5, total=1.5))
    until(lambda: first.position > 0.7)
    second = player.switch(part_of("two.mp3", first.position, total=1.5))
    assert second.over.wait(20) and second.finished and second.problem is None
    frames = np.frombuffer(Path(program + ".pcm").read_bytes(), "<u4")
    moments = (frames & ((1 << START_BITS) - 1)).astype(np.int64)
    assert set((frames >> START_BITS).tolist()) == {1, 2} and len(made) == 1
    assert abs(moments - round(0.5 * RATE) - np.arange(moments.size)).max() <= 1
    assert moments.size == pytest.approx(RATE, abs=2)


@linux
def test_stopping_ends_the_program_and_what_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
open(sys.argv[0] + ".pid", "w").write(str(child.pid) + "\\n")
time.sleep(600)
"""
    program = _program(tmp_path, body)
    monkeypatch.setattr(sound, "_PROGRAMS", (("player", ()),))
    output = PipeOutput(which=lambda _name: program)
    output.start(RATE, CHANNELS)
    told = Path(program + ".pid")
    until(lambda: told.exists() and told.read_text().endswith("\n"))
    assert output.write(BLOCK) in (True, False)  # a program that reads nothing holds up nobody
    asked = time.monotonic()
    output.stop()
    assert time.monotonic() - asked < 1.0
    child = int(told.read_text())

    def gone() -> bool:
        try:
            return Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
        except OSError:
            return True

    until(gone)


@linux
def test_a_program_that_ends_early_is_told_and_the_position_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = _program(tmp_path, "raise SystemExit(1)")
    monkeypatch.setattr(sound, "_PROGRAMS", (("player", ()),))
    song = FakeSource({"song.mp3": 2})
    run = played_by(lambda: PipeOutput(which=lambda _name: program), song, Part(SONG, 0, 0, 2))
    assert run.over.wait(20)
    assert run.problem is not None and run.problem.kind == BROKEN
    assert run.finished and run.error is None
    assert run.played == pytest.approx(2, abs=0.1)  # what the program took with it counts


def test_the_guard_of_these_tests_holds() -> None:
    """The window's own output is replaced, and the real functions are out of reach."""
    assert isinstance(sound.default_output(), FakeOutput)
    with pytest.raises(AssertionError):
        WaveOut().available()
    assert not PipeOutput().available()
