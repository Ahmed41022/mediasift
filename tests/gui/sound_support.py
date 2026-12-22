"""A sound output nobody can hear: it keeps what is written, and its time is set by the test."""

from __future__ import annotations

import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import numpy as np

from mediasift.gui.sound import SilentOutput, SoundError

RATE, CHANNELS = 44100, 2
FRAME = 2 * CHANNELS


class FakeOutput:
    """``heard`` is how many seconds the pretended loudspeaker has played: a test moves it on,
    or leaves ``by_itself`` on, which plays everything at once."""

    room = 0.4

    def __init__(self, *, by_itself: bool = False, fails: str = "", present: bool = True) -> None:
        self.by_itself = by_itself
        self.fails = fails  # "start", "write" or "cut"
        self.present = present
        self.heard = 0.0
        self.blocks: list[bytes] = []
        self.started = 0
        self.stopped = 0
        self.cuts = 0
        self.threads: set[str] = set()

    @property
    def data(self) -> bytes:
        return b"".join(self.blocks)

    @property
    def written(self) -> float:
        return sum(map(len, self.blocks)) / (RATE * FRAME)

    def _note(self) -> None:
        self.threads.add(threading.current_thread().name)

    def available(self) -> bool:
        self._note()
        return self.present

    def start(self, rate: int, channels: int) -> None:
        self._note()
        assert (rate, channels) == (RATE, CHANNELS)
        if self.fails == "start":
            raise SoundError("broken", "the pretended device cannot be opened")
        self.started += 1

    def write(self, block: bytes) -> bool:
        self._note()
        assert self.started and not self.stopped, "written to a closed output"
        if self.fails == "write" and self.blocks:
            raise SoundError("broken", "the pretended device was unplugged")
        if self.written - self.played_seconds() >= self.room:
            return False
        self.blocks.append(block)
        return True

    def played_seconds(self) -> float:
        self._note()
        return self.written if self.by_itself else min(self.heard, self.written)

    def cut(self) -> float:
        self._note()
        assert self.started and not self.stopped, "cut after it was closed"
        if self.fails == "cut":
            raise SoundError("broken", "the pretended device was unplugged")
        heard = self.played_seconds()
        self.blocks = [self.data[: round(heard * RATE) * FRAME]]
        self.cuts += 1
        return heard

    def stop(self) -> None:
        self._note()
        self.stopped += 1


class FakeSource:
    """Stands for ``api.open_pcm``: each frame says which file and which moment it is.

    The two channels of a frame are the file's number and the tenth of a second in that file.
    """

    def __init__(self, lengths: dict[str, float]) -> None:
        self.lengths = lengths
        self.opened: list[tuple[str, float]] = []
        self.closed = 0

    def __call__(
        self, path: Path, start: float, rate: int, channels: int
    ) -> Generator[bytes, None, None]:
        self.opened.append((path.name, start))
        number = list(self.lengths).index(path.name) + 1
        try:
            tenth = round(start * 10)
            while tenth < round(self.lengths[path.name] * 10):
                yield (number.to_bytes(2, "little") + tenth.to_bytes(2, "little")) * (rate // 10)
                tenth += 1
        finally:
            self.closed += 1


START_BITS = 26


class ExactSource:
    """Like ``FakeSource``, but each frame is a number of its own: which file it is of, and
    the how manyeth *of the recording* it is. ``starts``: the moment of the recording at which
    each file begins. ``delay``: seconds a decoder takes to start."""

    def __init__(
        self, lengths: dict[str, float], starts: dict[str, float] | None = None, delay: float = 0
    ) -> None:
        self.lengths, self.starts, self.delay = lengths, starts or {}, delay
        self.opened: list[str] = []
        self.closed = 0

    def __call__(
        self, path: Path, start: float, rate: int, channels: int
    ) -> Generator[bytes, None, None]:
        assert (rate, channels) == (RATE, CHANNELS)
        name = path.name
        self.opened.append(name)
        try:
            time.sleep(self.delay)
            first = round((self.starts.get(name, 0.0) + start) * RATE)
            end = round((self.starts.get(name, 0.0) + self.lengths[name]) * RATE)
            number = (list(self.lengths).index(name) + 1) << START_BITS
            for at in range(first, end, RATE // 10):
                frames = np.arange(at, min(at + RATE // 10, end), dtype="<u4")
                yield (frames + number).astype("<u4").tobytes()
        finally:
            self.closed += 1


class Loudspeaker(SilentOutput):
    """Plays by the clock and keeps what somebody in front of it would have heard: ``frames``.
    ``gaps``: seconds of silence between two sounds because the second came too late."""

    def __init__(self, breaks_at_cut: bool = False) -> None:
        super().__init__(time.perf_counter)  # Windows' monotonic clock ticks every 16 ms
        self.breaks_at_cut = breaks_at_cut
        self.gaps: list[float] = []
        self.stopped = self.cuts = 0
        self._sound = b""

    @property
    def frames(self) -> np.ndarray[Any, np.dtype[np.uint32]]:
        return np.frombuffer(self._sound, "<u4")

    def write(self, block: bytes) -> bool:
        late = self._elapsed() - self._taken
        if not super().write(block):
            return False
        if self._sound and late > 0:
            self.gaps.append(late)
        self._sound += block
        return True

    def cut(self) -> float:
        if self.breaks_at_cut:
            raise SoundError("broken", "unplugged while switching")
        heard = super().cut()
        self._sound = self._sound[: round(heard * RATE) * FRAME]
        self.cuts += 1
        return heard

    def stop(self) -> None:
        if self._begun is not None:
            self._sound = self._sound[: round(self.played_seconds() * RATE) * FRAME]
        self.stopped += 1
        super().stop()


def moments(data: bytes) -> list[tuple[int, int]]:
    """(file number, tenth of a second in it) for each tenth of a second of ``data``; (0, 0)
    for silence. For sound made by ``FakeSource``."""
    size = RATE // 10 * FRAME
    return [
        (
            int.from_bytes(data[at : at + 2], "little"),
            int.from_bytes(data[at + 2 : at + 4], "little"),
        )
        for at in range(0, len(data), size)
    ]
