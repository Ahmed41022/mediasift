"""Fake disks to measure the I/O profiles with, as no real hard disk or share was at hand.

``python -m tests.jobs.disk_model`` prints how long jobs take on them with 1 to 8 readers
(it takes three minutes, nearly all of them asleep).

The hard disk serves one request at a time, in the order they come. A request that does not go
on where the last one ended costs a seek; files lie one after the other in the order of their
names. The share answers every request after a delay, and more slowly for all once it has more
requests than it can take. Real drives differ: they reorder requests, and files lie in pieces.
"""

from __future__ import annotations

import random
import statistics
import threading
import time
from collections import deque
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.core.storage import Disk, Disks, StorageKind
from mediasift.core.types import FileSignature
from mediasift.jobs import runner
from mediasift.jobs.context import JobContext
from mediasift.jobs.runner import run_bounded

MB = 1_000_000


@dataclass(frozen=True)
class FakeFile:
    """A file of a fake disk. ``place`` is its position there."""

    path: Path
    signature: FileSignature
    place: int


def files_on(disk: str, count: int, size: int, dev: int = 1) -> list[FakeFile]:
    """Files of folder ``disk``, in the order they lie in."""
    return [
        FakeFile(Path(f"/{disk}/{i // 20:03}/{i % 20:03}.jpg"), FileSignature(size, 0, dev, 1), i)
        for i in range(count)
    ]


class FakeProbe:
    """Knows the kind of a disk by the first folder of a path: ``/hdd-1/...``."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def disk_of(self, folder: str) -> Disk:
        self.asked.append(folder)
        name = Path(folder).parts[1]
        return Disk(StorageKind(name.split("-")[0]), name)


class _InTurn:
    """A lock that is given in the order it was asked for. ``threading.Lock`` often goes back
    to the thread that just released it, which would hide what several readers do to a disk."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: deque[threading.Event] = deque()

    @contextmanager
    def turn(self) -> Iterator[None]:
        mine = threading.Event()
        with self._lock:
            self._queue.append(mine)
            if self._queue[0] is mine:
                mine.set()
        mine.wait()
        try:
            yield
        finally:
            with self._lock:
                self._queue.popleft()
                if self._queue:
                    self._queue[0].set()


@dataclass
class FakeHardDisk:
    """``busy`` adds up what the requests cost, without the inaccuracy of sleeping."""

    seek: float = 0.012
    speed: float = 150 * MB
    chunk: int = MB
    seeks: int = 0
    busy: float = 0.0
    _turns: _InTurn = field(default_factory=_InTurn)
    _head: tuple[int, int] = (-1, 0)

    def read(self, file: FakeFile) -> None:
        size = file.signature.size
        for offset in range(0, size, self.chunk):
            end = min(size, offset + self.chunk)
            with self._turns.turn():
                away = self._head != (file.place, offset)
                cost = (end - offset) / self.speed + (self.seek if away else 0.0)
                self.seeks += away
                self.busy += cost
                time.sleep(cost)
                self._head = (file.place, end) if end < size else (file.place + 1, 0)


@dataclass
class FakeShare:
    """``takes`` requests at a time are answered after ``delay``; more slow each other down."""

    delay: float = 0.005
    takes: int = 4
    chunk: int = MB
    most: int = 0
    _active: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def read(self, file: FakeFile) -> None:
        for _ in range(0, file.signature.size, self.chunk):
            with self._lock:
                self._active += 1
                self.most = max(self.most, self._active)
                crowd = max(1.0, self._active / self.takes)
            # Waiting for a turn costs the first factor, the server's extra work the second.
            time.sleep(self.delay * crowd * crowd)
            with self._lock:
                self._active -= 1


def elapsed(
    files: Sequence[FakeFile],
    disk: FakeHardDisk | FakeShare,
    *,
    decode: float = 0.0,
    workers: int = 0,
    hdd_workers: int = 1,
) -> float:
    """Seconds to read the files and decode them, in ``decode`` seconds on average.

    ``workers`` 0 uses the profiles.
    """

    def work(file: FakeFile) -> None:
        disk.read(file)
        if decode:
            # Not the same for every file, or the readers fall into step.
            time.sleep(decode * random.Random(file.place).uniform(0.5, 1.5))

    started = time.perf_counter()
    outcomes = run_bounded(
        files,
        work,
        job=JobContext(),
        workers=workers,
        file_of=lambda file: file,
        hdd_workers=hdd_workers,
    )
    for outcome in outcomes:
        outcome.unwrap()
    return time.perf_counter() - started


JOBS = [
    ("hash 5 MB files", 30, 5 * MB, 0.0),
    ("pictures 4 MB, 80 ms", 30, 4 * MB, 0.080),
    ("pictures 2 MB, 80 ms", 30, 2 * MB, 0.080),
    ("pictures 4 MB, 250 ms", 30, 4 * MB, 0.250),
    ("songs 6 MB, 1 s", 10, 6 * MB, 1.0),
    ("songs 30 MB, 1 s", 10, 30 * MB, 1.0),
]


def _median(job: tuple[str, int, int, float], chunk: int, workers: int, hdd_workers: int) -> float:
    _, count, size, decode = job
    times = []
    for seed in range(3):
        files = files_on("hdd-1", count, size)
        random.Random(seed).shuffle(files)
        disk = FakeHardDisk(chunk=chunk)
        times.append(elapsed(files, disk, decode=decode, workers=workers, hdd_workers=hdd_workers))
    return statistics.median(times)


def table() -> None:
    """Print the medians. Every fake disk is its own, so many are timed at the same time."""
    runner.Disks = lambda: Disks("auto", FakeProbe())  # type: ignore[assignment,misc]
    print("hard disk, seconds: 8 readers as they come, then the profile with that many readers")
    ways = [(8, 1), (0, 1), (0, 2), (0, 3), (0, 8)]
    with ThreadPoolExecutor(12) as pool:
        # How much the system reads at a time for a decoder is not known: two guesses.
        for chunk in (MB // 4, MB):
            rows = [[pool.submit(_median, job, chunk, *way) for way in ways] for job in JOBS]
            for job, row in zip(JOBS, rows, strict=True):
                times = " | ".join(
                    f"{name} {took.result():5.1f}"
                    for name, took in zip(("today", "1", "2", "3", "8"), row, strict=True)
                )
                print(f"{chunk // 1000:5} kB requests, {job[0]:22} {times}")
    print("network folder, seconds, 200 files of 5 MB; 4 is the profile")
    files = files_on("network-1", 200, 5 * MB)
    for takes in (4, 1000):
        row_of = {n: elapsed(files, FakeShare(takes=takes), workers=n) for n in (1, 2, 4, 8)}
        times = " | ".join(f"{n} {took:5.2f}" for n, took in row_of.items())
        print(f"takes {takes:4} requests at a time  {times}")


if __name__ == "__main__":
    table()
