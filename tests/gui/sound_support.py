"""A sound output nobody can hear: it keeps what is written, and its time is set by the test."""

from __future__ import annotations

import threading
from collections.abc import Generator
from pathlib import Path

from mediasift.gui.sound import SoundError

RATE, CHANNELS = 44100, 2
FRAME = 2 * CHANNELS


class FakeOutput:
    """``heard`` is how many seconds the pretended loudspeaker has played: a test moves it on,
    or leaves ``by_itself`` on, which plays everything at once."""

    room = 0.4

    def __init__(self, *, by_itself: bool = False, fails: str = "", present: bool = True) -> None:
        self.by_itself = by_itself
        self.fails = fails  # "start" or "write"
        self.present = present
        self.heard = 0.0
        self.blocks: list[bytes] = []
        self.started = 0
        self.stopped = 0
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
