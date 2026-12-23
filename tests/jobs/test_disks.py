"""Each slow disk has a limit of its own. The disks are fake: see ``disk_model``."""

from __future__ import annotations

import itertools
import random
import threading
from collections import Counter
from collections.abc import Iterator

import pytest

from mediasift.core import storage
from mediasift.core.errors import JobCancelled
from mediasift.core.storage import Disks
from mediasift.jobs import runner
from mediasift.jobs.context import JobContext
from mediasift.jobs.runner import LOOK_AHEAD, NETWORK_WORKERS, run_bounded
from tests.jobs.disk_model import (
    MB,
    FakeFile,
    FakeHardDisk,
    FakeProbe,
    FakeShare,
    elapsed,
    files_on,
)

TIMEOUT = 20.0


@pytest.fixture(autouse=True)
def probe(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProbe]:
    storage.configure()
    fake = FakeProbe()
    monkeypatch.setattr(runner, "Disks", lambda: Disks(probe=fake))
    monkeypatch.setattr("os.cpu_count", lambda: 8)
    yield fake
    storage.configure()


def disk_name(file: FakeFile) -> str:
    return file.path.parts[1]


def same(file: FakeFile) -> FakeFile:
    return file


class Together:
    """Work that notes how many files of each disk are open at the same time.

    A file waits a moment for company, so that a limit that is too high shows.
    """

    def __init__(self) -> None:
        self.most: Counter[str] = Counter()
        self.order: list[FakeFile] = []
        self._now: Counter[str] = Counter()
        self._lock = threading.Lock()
        self._pause = threading.Event()

    def __call__(self, file: FakeFile) -> int:
        name = disk_name(file)
        with self._lock:
            self.order.append(file)
            self._now[name] += 1
            self.most[name] = max(self.most[name], self._now[name])
        self._pause.wait(0.02)
        with self._lock:
            self._now[name] -= 1
        return file.place


def mixed(*disks: str, count: int = 24) -> list[FakeFile]:
    files = [f for dev, disk in enumerate(disks, 1) for f in files_on(disk, count, 1, dev)]
    random.Random(3).shuffle(files)
    return files


def run(files: list[FakeFile], work: Together, workers: int = 0, hdd_workers: int = 1) -> None:
    outcomes = run_bounded(
        files, work, job=JobContext(), workers=workers, file_of=same, hdd_workers=hdd_workers
    )
    done = [outcome.item for outcome in outcomes if outcome.unwrap() == outcome.item.place]
    assert sorted(done, key=str) == sorted(files, key=str)


def test_every_disk_has_its_own_limit(probe: FakeProbe) -> None:
    work = Together()
    run(mixed("ssd-1", "unknown-1", "hdd-1", "hdd-2", "network-1"), work)
    assert work.most["hdd-1"] == work.most["hdd-2"] == 1
    assert work.most["network-1"] == NETWORK_WORKERS
    assert 1 < work.most["ssd-1"] <= 8 and 1 < work.most["unknown-1"] <= 8
    assert len(probe.asked) == 5


def test_decoding_jobs_choose_the_number_for_a_hard_disk() -> None:
    two, usual = Together(), Together()
    run(mixed("hdd-1", "hdd-2"), two, hdd_workers=2)
    assert two.most == {"hdd-1": 2, "hdd-2": 2}
    run(mixed("hdd-1"), usual, hdd_workers=0)
    assert usual.most == {"hdd-1": 8}


def test_workers_win_over_the_disks(probe: FakeProbe) -> None:
    work = Together()
    files = mixed("hdd-1")
    run(files, work, workers=3)
    assert work.most == {"hdd-1": 3}
    assert probe.asked == []


@pytest.mark.parametrize(
    ("profile", "expected"),
    [("ssd", {"ssd-1": 8}), ("hdd", {"ssd-1": 1}), ("network", {"ssd-1": 4})],
)
def test_the_profile_wins_over_what_was_found(profile: str, expected: dict[str, int]) -> None:
    storage.configure(profile)
    work = Together()
    run(mixed("ssd-1"), work)
    assert work.most == expected


def test_without_files_nothing_changes(probe: FakeProbe) -> None:
    assert len(list(run_bounded(range(100), str, job=JobContext()))) == 100
    assert probe.asked == []


def test_a_hard_disk_is_read_by_folder_and_name() -> None:
    files = mixed("hdd-1", count=200)
    work = Together()
    first_pulled = threading.Event()

    def source() -> Iterator[FakeFile]:
        yield from files
        first_pulled.set()

    def held(file: FakeFile) -> int:
        first_pulled.wait(TIMEOUT)  # so that all are known when the first is done
        work.order.append(file)
        return file.place

    list(run_bounded(source(), held, job=JobContext(), file_of=same))
    places = [file.place for file in work.order]
    assert sorted(places) == list(range(200))
    # Four were handed out as they came; the lift then goes up twice at most.
    jumps = sum(b != a + 1 for a, b in itertools.pairwise(places))
    assert jumps <= 12
    assert sum(b < a for a, b in itertools.pairwise(places[4:])) <= 1


def test_files_that_were_passed_wait_for_the_next_round() -> None:
    lane: runner._Lane[str] = runner._Lane(1, window=1)

    def add(*names: str) -> None:
        for name in names:
            lane.add(name, ("folder", name))
        lane.feed()

    def take() -> str:
        task = lane.tasks.get_nowait()
        assert task is not None
        lane.in_flight -= 1
        lane.feed()
        return task[0]

    add("m")
    add("b", "z", "a", "n")
    assert take() == "m"
    add("c", "o")  # new files before the place do not keep "z" waiting
    assert [take() for _ in range(6)] == ["n", "o", "z", "a", "b", "c"]


def test_a_slow_disk_does_not_hold_up_a_fast_one() -> None:
    slow = files_on("hdd-1", 400, 1)
    fast = files_on("ssd-1", 400, 1, dev=2)
    release = threading.Event()

    def work(file: FakeFile) -> None:
        if disk_name(file) == "hdd-1":
            assert release.wait(TIMEOUT)

    seen: Counter[str] = Counter()
    for outcome in run_bounded([*slow, *fast], work, job=JobContext(), file_of=same):
        outcome.unwrap()
        seen[disk_name(outcome.item)] += 1
        if seen["ssd-1"] == 400 and not release.is_set():
            assert seen["hdd-1"] == 0
            release.set()
    assert seen == {"hdd-1": 400, "ssd-1": 400}


def test_only_so_many_items_are_pulled_ahead() -> None:
    pulled = 0

    def source() -> Iterator[FakeFile]:
        nonlocal pulled
        for file in files_on("hdd-1", 5000, 1):
            pulled += 1
            yield file

    outcomes = run_bounded(source(), lambda _: None, job=JobContext(), file_of=same)
    for done in range(1, 3001):
        next(outcomes)
        assert pulled <= done + LOOK_AHEAD + 8 * runner.AUTO_WINDOW_PER_WORKER
    outcomes.close()


def test_a_cancel_drops_what_waits_for_a_hard_disk() -> None:
    job = JobContext()
    all_pulled, started = threading.Event(), []

    def source() -> Iterator[FakeFile]:
        yield from files_on("hdd-1", 100, 1)
        all_pulled.set()

    def work(file: FakeFile) -> int:
        started.append(file)
        assert all_pulled.wait(TIMEOUT)
        if len(started) == 2:
            job.cancel.cancel()
        return file.place

    got = []
    with pytest.raises(JobCancelled):
        for outcome in run_bounded(source(), work, job=job, file_of=same):
            got.append(outcome.item)
    assert got == started  # what ran is kept, and nothing else was started
    assert len(got) == 2


def test_a_worker_that_is_cancelled_drops_what_waits() -> None:
    started = []

    def work(file: FakeFile) -> None:
        started.append(file)
        raise JobCancelled("stop")

    with pytest.raises(JobCancelled):
        list(run_bounded(files_on("hdd-1", 100, 1), work, job=JobContext(), file_of=same))
    assert len(started) == 1


def test_an_error_of_the_source_comes_after_everything_pulled() -> None:
    def source() -> Iterator[FakeFile]:
        yield from files_on("hdd-1", 50, 1)
        raise OSError("the index went away")

    got = []
    with pytest.raises(OSError, match="went away"):
        for outcome in run_bounded(source(), lambda _: None, job=JobContext(), file_of=same):
            got.append(outcome.item.place)
    assert sorted(got) == list(range(50))


def test_closing_early_ends_the_threads_of_every_disk() -> None:
    outcomes = run_bounded(
        mixed("ssd-1", "hdd-1", "network-1"), Together(), job=JobContext(), file_of=same
    )
    next(outcomes)
    outcomes.close()  # the fixture of this folder looks for threads left behind


def test_the_profile_makes_a_hard_disk_at_least_twice_as_fast() -> None:
    files = files_on("hdd-1", 30, 5 * MB)
    random.Random(1).shuffle(files)
    today, profile = FakeHardDisk(), FakeHardDisk()
    elapsed(files, today, workers=8)
    elapsed(files, profile)
    # The disk is never idle here, so its own count is the time, without the errors of sleeping.
    assert today.busy >= 2 * profile.busy
    assert profile.seeks < len(files) < today.seeks


def test_a_share_gets_four_requests_at_a_time() -> None:
    share = FakeShare(delay=0.01)
    elapsed(files_on("network-1", 40, 2 * MB), share)
    assert share.most == NETWORK_WORKERS
