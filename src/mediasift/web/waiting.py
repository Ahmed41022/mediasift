"""The two threads that own a library, as seen from the threads that answer phones.

A ``Library`` belongs to the thread that opened it. ``LibraryReader`` opens one of its own, for
reading only, which never waits for a scan. ``LibraryWriter`` hands work to the window's thread
and knows the one hard rule about it: a phone must not hear "busy" about something that is, or
will be, saved.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from concurrent.futures import wait as wait_for
from pathlib import Path
from typing import Any, TypeVar

from mediasift.api import JobCancelled, Library, LibraryBusy
from mediasift.web.errors import Dropped, Refused

log = logging.getLogger(__name__)

T = TypeVar("T")
Write = Callable[[Callable[[Library], Any]], "Future[Any]"]

_SLICE = 0.1
"""Seconds between two looks at whether the server stops."""


def _done(future: Future[Any], seconds: float | None, stopping: threading.Event) -> bool:
    """Wait until ``future`` has ended (True), ``seconds`` have passed or the server stops."""
    ends = None if seconds is None else time.monotonic() + seconds
    while not future.done():
        left = _SLICE if ends is None else min(_SLICE, ends - time.monotonic())
        if left <= 0 or stopping.is_set():
            return future.done()
        wait_for([future], timeout=left)
    return True


def _result(future: Future[Any]) -> Any:
    try:
        return future.result()
    except (CancelledError, JobCancelled, LibraryBusy):
        raise Refused("busy") from None


class LibraryWriter:
    """Runs work on the thread of the writing library through the function it is given."""

    def __init__(self, write: Write, patience: float, stopping: threading.Event) -> None:
        self._write = write
        self._patience = patience
        self._stopping = stopping

    def run(self, work: Callable[[Library], T]) -> T:
        """The answer of ``work``. ``Refused("busy")`` means that it never ran and never will."""
        future = self._write(work)
        if not _done(future, self._patience, self._stopping):
            future.cancel()
        # Calling back does nothing to work that began just now: only its end is the truth.
        if not _done(future, None, self._stopping):
            raise Dropped
        result: T = _result(future)
        return result


class LibraryReader:
    """A thread with a library of its own, open for reading, that answers in order."""

    def __init__(self, directory: Path, patience: float, stopping: threading.Event) -> None:
        self._directory = directory
        self._patience = patience
        self._stopping = stopping
        self._opened: Future[None] = Future()
        self._queue: queue.Queue[tuple[Future[Any], Callable[[Library], Any]] | None] = (
            queue.Queue()
        )
        self.thread = threading.Thread(
            target=self._loop, name="mediasift-phone-reader", daemon=True
        )

    def start(self) -> None:
        """Open the library. Raises what ``Library.open`` raises, or ``TimeoutError``."""
        self.thread.start()
        self._opened.result(self._patience)

    def stop(self) -> None:
        """End the thread after the question it is at. Those that wait are told to go."""
        self._queue.put(None)

    def ask(self, work: Callable[[Library], T]) -> T:
        """The answer of ``work``, or ``Refused("busy")`` when it takes too long."""
        future: Future[Any] = Future()
        self._queue.put((future, work))
        if not _done(future, self._patience, self._stopping):
            future.cancel()
            raise Dropped if self._stopping.is_set() else Refused("busy")
        result: T = _result(future)
        return result

    def _loop(self) -> None:
        try:
            library = Library.open(self._directory, write=False)
        except BaseException as exc:  # noqa: BLE001 - handed to the thread that starts the server
            self._opened.set_exception(exc)
            return
        with library:
            self._opened.set_result(None)
            while (task := self._queue.get()) is not None:
                self._answer(library, *task)

    @staticmethod
    def _answer(library: Library, future: Future[Any], work: Callable[[Library], Any]) -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = work(library)
        except BaseException as exc:  # noqa: BLE001 - handed to the thread that asked
            future.set_exception(exc)
        else:
            future.set_result(result)
