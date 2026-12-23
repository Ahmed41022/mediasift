"""Run work on a bounded pool of threads, with a limit of its own for each slow disk."""

from __future__ import annotations

import heapq
import itertools
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from typing import Generic, TypeVar, cast

from mediasift.core.errors import JobCancelled
from mediasift.core.storage import Disk, Disks, StorageKind, StoredFile
from mediasift.jobs.context import CancelToken, JobContext

T = TypeVar("T")
R = TypeVar("R")
E = TypeVar("E", bound=Exception)

MAX_AUTO_WORKERS = 8
AUTO_WINDOW_PER_WORKER = 4
THREAD_PREFIX = "mediasift-worker"

# A hard disk has one head: a second reader makes it jump between two files. A server answers a
# few requests at a time as fast as one, and many choke small ones.
HDD_WORKERS = 1
NETWORK_WORKERS = 4

# Items pulled ahead when files of several disks may be mixed, so that a full hard disk does not
# keep the others waiting, and so that its files can be read in the order they lie in. About a
# kilobyte each.
LOOK_AHEAD = 1000

# A wait on a lock cannot be interrupted by Ctrl+C on Windows, so the caller's thread never waits
# longer than this. It also sets how soon progress made inside one long item is reported.
_POLL_SECONDS = 0.1

# How long an interrupted run waits for workers before leaving them behind.
_GRACE_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class Outcome(Generic[T, R]):
    """One finished item: ``error`` is None when the work returned ``value``."""

    item: T
    value: R | None = None
    error: Exception | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def unwrap(self) -> R:
        """Return the value, or raise the error."""
        if self.error is not None:
            raise self.error
        return cast(R, self.value)


def run_bounded(
    items: Iterable[T],
    work: Callable[[T], R],
    *,
    job: JobContext,
    workers: int = 0,
    window: int = 0,
    file_of: Callable[[T], StoredFile] | None = None,
    hdd_workers: int = HDD_WORKERS,
) -> Generator[Outcome[T, R], None, None]:
    """Run ``work`` on every item in worker threads and yield outcomes in completion order.

    Items are pulled lazily on the caller's thread. At most ``window`` items are pulled but not
    yet yielded, finished ones included, so a slow consumer slows the workers down instead of
    filling memory. ``workers=0`` and ``window=0`` pick sensible values.

    ``file_of`` says which file ``work`` reads for an item. When ``workers`` is 0, each hard disk
    then gets ``hdd_workers`` threads and each network share ``NETWORK_WORKERS``, while SSDs and
    unknown disks share the usual number. ``window`` holds for each of them, and up to
    ``LOOK_AHEAD`` more items are pulled so that a slow disk does not hold up the others. The
    items that wait for a hard disk are started by folder and name, as neighbours usually lie
    together; other items start in the order they come. ``hdd_workers`` 0 treats hard disks like
    the others: right where decoding takes many times longer than reading, or where little is
    read of each file.

    - An exception from ``work`` becomes an outcome with ``error`` set.
    - When the job is cancelled, or ``work`` or ``items`` raises ``JobCancelled``, nothing more is
      started. Outcomes that are complete, and those of items already running, are still yielded
      so their work is not lost; then ``JobCancelled`` is raised. This holds even if the cancel
      came too late to skip anything: a cancelled job never looks like a complete one. A consumer
      that wants those last outcomes must not check the token inside its own loop.
    - Another exception from ``items`` is raised after everything already pulled has been
      processed and yielded. It wins over a cancel that arrives meanwhile.
    - Closing the generator early skips queued items and waits for running ones. Without a
      cancel they run to their end, as nothing else can tell them to stop.
    - ``KeyboardInterrupt`` and ``SystemExit``, on either side, cancel the job's token so running
      work stops at its next check, and are raised without yielding anything more. A worker that
      is stuck, say on a dead network share, is left behind after a short wait.

    Use ``contextlib.closing`` when the generator is kept in a variable and the loop may be left
    early.
    """
    if workers < 0 or window < 0 or hdd_workers < 0:
        raise ValueError("workers, window and hdd_workers must not be negative")
    by_disk = None
    if file_of is not None and not workers:
        disks = Disks()
        if disks.tells_apart:
            by_disk = _LaneOfDisk(file_of, disks, window, hdd_workers)
    workers = workers or min(MAX_AUTO_WORKERS, os.cpu_count() or 1)
    window = window or workers * AUTO_WINDOW_PER_WORKER
    pool = _Pool(work, job.cancel, workers, window, by_disk)
    limit = window if by_disk is None else window + LOOK_AHEAD
    return _outcomes(pool, iter(items), job, limit)


def _outcomes(
    pool: _Pool[T, R], source: Iterator[T], job: JobContext, limit: int
) -> Generator[Outcome[T, R], None, None]:
    failure: Exception | None = None
    grace: float | None = None
    pulling = True
    try:
        while True:
            job.deliver_progress()
            if job.cancelled:
                pulling = False
                pool.skip_queued()
            # One pull and at most one yield per turn: workers stay fed while the consumer is
            # busy, and finished outcomes do not wait for a slow source to fill the window.
            if pulling and pool.held < limit:
                try:
                    pool.submit(next(source))
                except StopIteration:
                    pulling = False
                except Exception as error:  # noqa: BLE001 - raised below, after the drain
                    failure, pulling = error, False
                    if isinstance(error, JobCancelled):
                        pool.skip_queued()
            if not pool.held:
                if pulling:
                    continue
                break
            has_room = pulling and pool.held < limit
            result = pool.take(0 if has_room else _POLL_SECONDS)
            if isinstance(result, Outcome):
                yield result
            elif isinstance(result, _Stopped):
                if isinstance(result.error, JobCancelled):
                    failure, pulling = failure or result.error, False
                elif result.error is not None:
                    raise result.error
        if failure is not None:
            raise failure
        job.raise_if_cancelled()
    except (KeyboardInterrupt, SystemExit):
        job.cancel.cancel()
        grace = _GRACE_SECONDS
        raise
    finally:
        failure = None  # its traceback points to this frame: do not leave a cycle behind
        pool.close(grace)


@dataclass(frozen=True, slots=True)
class _Stopped:
    """An item without an outcome: skipped (no error), cancelled, or ended by a BaseException."""

    error: BaseException | None = None


# Folder and name of a file on a hard disk; equal for items that keep the order they come in.
_Order = tuple[str, str]
_NO_ORDER: _Order = ("", "")


class _Lane(Generic[T]):
    """The items of one disk, with threads of their own. Only the caller's thread changes it.

    At most ``window`` items are handed to the threads and not yet taken back. The others wait
    in ``_now``, or in ``_next`` when their place has been passed: like a lift, the disk is read
    in one direction and then from the start again, so nothing waits forever.
    """

    def __init__(self, workers: int, window: int = 0) -> None:
        self.workers = workers
        self.window = window or workers * AUTO_WINDOW_PER_WORKER
        self.threads = 0
        self.in_flight = 0
        # An item and its lane, or None, which ends a worker.
        self.tasks: SimpleQueue[_Task[T] | None] = SimpleQueue()
        self._now: list[tuple[_Order, int, T]] = []
        self._next: list[tuple[_Order, int, T]] = []
        self._count = itertools.count()  # no two entries are equal: items are never compared
        self._place = _NO_ORDER

    def add(self, item: T, order: _Order) -> None:
        heap = self._now if order >= self._place else self._next
        heapq.heappush(heap, (order, next(self._count), item))

    def feed(self) -> None:
        """Hand waiting items to the threads while the window has room."""
        while self.in_flight < self.window and (self._now or self._next):
            if not self._now:
                self._now, self._next = self._next, self._now
            self._place, _, item = heapq.heappop(self._now)
            self.tasks.put((item, self))
            self.in_flight += 1

    def drop_waiting(self) -> int:
        """Forget what waits, and return how many items that were."""
        dropped = len(self._now) + len(self._next)
        self._now.clear()
        self._next.clear()
        return dropped


_Task = tuple[T, _Lane[T]]


class _LaneOfDisk(Generic[T]):
    """Gives every hard disk and network share a lane of its own; None is the usual one."""

    def __init__(
        self,
        file_of: Callable[[T], StoredFile],
        disks: Disks,
        window: int,
        hdd_workers: int,
    ) -> None:
        self._file_of = file_of
        self._disks = disks
        self._window = window
        self._workers = {StorageKind.HDD: hdd_workers, StorageKind.NETWORK: NETWORK_WORKERS}
        self._lanes: dict[Disk, _Lane[T]] = {}

    def __call__(self, item: T) -> tuple[_Lane[T] | None, _Order]:
        file = self._file_of(item)
        disk = self._disks.of_file(file)
        workers = self._workers.get(disk.kind)
        if not workers:
            return None, _NO_ORDER
        lane = self._lanes.get(disk)
        if lane is None:
            lane = self._lanes[disk] = _Lane(workers, self._window)
        if disk.kind is not StorageKind.HDD:
            return lane, _NO_ORDER
        return lane, (str(file.path.parent), file.path.name)


class _Pool(Generic[T, R]):
    """Threads fed by one queue for each lane. Every item handed to them comes back through
    ``take`` exactly once.

    ``concurrent.futures`` is not used for two reasons: it costs more per item, and the
    interpreter joins its threads at exit, so one read stuck on a dead network share would block
    even a second Ctrl+C. Workers only read and compute, so daemon threads are safe here.
    """

    def __init__(
        self,
        work: Callable[[T], R],
        cancel: CancelToken,
        workers: int,
        window: int = 0,
        by_disk: _LaneOfDisk[T] | None = None,
    ) -> None:
        self.held = 0  # items submitted and neither taken back nor dropped
        self._work = work
        self._cancel = cancel
        self._usual: _Lane[T] = _Lane(workers, window)
        self._by_disk = by_disk
        self._skip = False
        self._lanes: list[_Lane[T]] = []
        self._threads: list[threading.Thread] = []
        self._results: SimpleQueue[tuple[_Lane[T], Outcome[T, R] | _Stopped]] = SimpleQueue()

    def submit(self, item: T) -> None:
        lane, order = self._by_disk(item) if self._by_disk is not None else (None, _NO_ORDER)
        lane = lane or self._usual
        if lane.threads < lane.workers:
            self._start_thread(lane)
        lane.add(item, order)
        lane.feed()
        self.held += 1

    def take(self, timeout: float) -> Outcome[T, R] | _Stopped | None:
        """Return a finished item, or None when there is none within ``timeout`` seconds."""
        try:
            if timeout > 0:
                lane, result = self._results.get(timeout=timeout)
            else:
                lane, result = self._results.get_nowait()
        except Empty:
            return None
        lane.in_flight -= 1
        self.held -= 1
        if self._skip:
            self.skip_queued()
        else:
            lane.feed()
        return result

    def skip_queued(self) -> None:
        """Skip what is queued and forget what waits. On the caller's thread only."""
        self._skip = True
        for lane in self._lanes:
            self.held -= lane.drop_waiting()

    def close(self, grace: float | None = None) -> None:
        """Skip what is queued, wait for what is running (up to ``grace``), end the threads."""
        self.skip_queued()
        for lane in self._lanes:
            for _ in range(lane.threads):
                lane.tasks.put(None)
        deadline = math.inf if grace is None else time.monotonic() + grace
        for thread in self._threads:
            # An abandoned generator can be closed by the garbage collector on one of its own
            # workers, or at interpreter exit when daemon threads no longer run.
            while (
                thread is not threading.current_thread()
                and not sys.is_finalizing()
                and thread.is_alive()
                and time.monotonic() < deadline
            ):
                thread.join(_POLL_SECONDS)

    def _start_thread(self, lane: _Lane[T]) -> None:
        name = f"{THREAD_PREFIX}-{len(self._threads)}"
        thread = threading.Thread(target=self._loop, args=(lane,), name=name, daemon=True)
        thread.start()
        if not lane.threads:
            self._lanes.append(lane)
        lane.threads += 1
        self._threads.append(thread)

    def _loop(self, lane: _Lane[T]) -> None:
        # No item or result is kept in a local here: an idle worker would keep it alive.
        while self._step(lane.tasks.get()):
            pass

    def _step(self, task: _Task[T] | None) -> bool:
        if task is None:
            return False
        if self._skip or self._cancel.cancelled:
            self._results.put((task[1], _Stopped()))
        else:
            self._results.put((task[1], self._attempt(task[0])))
        return True

    def _attempt(self, item: T) -> Outcome[T, R] | _Stopped:
        try:
            return Outcome(item, value=self._work(item))
        except JobCancelled as error:
            self._skip = True  # at once: the caller may be busy for a while
            return _Stopped(_without_own_frame(error))
        except Exception as error:  # noqa: BLE001 - one bad item must not stop the job
            return Outcome(item, error=_without_own_frame(error))
        except BaseException as error:  # noqa: BLE001 - raised again on the caller's thread
            self._skip = True
            return _Stopped(error)


def _without_own_frame(error: E) -> E:
    """Drop this module's frame from the traceback; it only tells that the pool called work."""
    if error.__traceback__ is not None:
        error.__traceback__ = error.__traceback__.tb_next
    return error
