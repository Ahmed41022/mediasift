"""The thread that owns the open library.

SQLite connections belong to the thread that opened them, and a long scan must not freeze
the window, so one thread opens the library and runs every piece of work, in the order it
was submitted. Results, errors and progress come back to the GUI thread through signals;
the callbacks given to ``submit`` always run on the GUI thread.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Signal

from mediasift.api import CancelToken, JobCancelled, JobContext, Library, Progress

log = logging.getLogger(__name__)

Work = Callable[[Library, JobContext], Any]
Opener = Callable[[], Library]


@dataclass(eq=False)
class _Task:
    id: int
    label: str
    work: Work
    quiet: bool
    cancel: CancelToken = field(default_factory=CancelToken)
    on_done: Callable[[Any], None] | None = None
    on_error: Callable[[BaseException], None] | None = None


class LibraryWorker(QObject):
    """Runs work against the library on its own thread, one piece at a time.

    *Jobs* (``quiet=False``) are what the user started: scans, searches, applying. They show
    in the job panel, can be cancelled, and emit ``changed`` when they succeed. *Quiet* work
    is a quick read for a view, such as a page of groups.
    """

    upgrading = Signal()  # an older library is upgraded before it is opened
    opened = Signal(object)  # the library folder (Path)
    open_failed = Signal(object)  # the exception
    job_started = Signal(int, str)  # task id, label
    job_progress = Signal(int, object)  # task id, Progress
    job_finished = Signal(int, object)  # task id, exception or None
    busy_changed = Signal(bool)
    changed = Signal()  # a job succeeded, so what is shown may be out of date
    failed = Signal(str, object)  # label, exception: work whose caller gave no on_error

    _opened_here = Signal(object, object)
    _done_here = Signal(object, object, object)

    def __init__(self, opener: Opener, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._opener = opener
        self._queue: queue.Queue[_Task | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._next_id = 0
        self._pending: dict[int, _Task] = {}
        self.directory: Path | None = None
        self._closed = False
        self._opened_here.connect(self._deliver_open)
        self._done_here.connect(self._deliver_done)

    @classmethod
    def for_path(cls, path: str | Path | None, parent: QObject | None = None) -> LibraryWorker:
        """A worker that opens the library in ``path`` (the default place when None)."""
        worker = cls(lambda: Library.open(path, on_upgrade=worker.upgrading.emit), parent)
        return worker

    # --- life ---

    def start(self) -> None:
        """Open the library on the worker thread. ``opened`` or ``open_failed`` follows."""
        if self._thread is not None:
            raise RuntimeError("the worker was started already")
        self._thread = threading.Thread(target=self._loop, name="mediasift-library", daemon=True)
        self._thread.start()

    def close(self, timeout: float = 30.0) -> bool:
        """Cancel everything, close the library and wait for the thread. False on time-out.

        Results that arrive afterwards are dropped: the widgets that asked may be gone.
        """
        self._closed = True
        for task in list(self._pending.values()):
            task.cancel.cancel()
        self._queue.put(None)
        thread, self._thread = self._thread, None
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    @property
    def busy(self) -> bool:
        """True while a job is queued or running."""
        return any(not task.quiet for task in self._pending.values())

    # --- work ---

    def submit(
        self,
        label: str,
        work: Work,
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        quiet: bool = False,
    ) -> int:
        """Queue ``work(library, job)``. Returns an id for ``cancel``."""
        self._next_id += 1
        task = _Task(self._next_id, label, work, quiet, on_done=on_done, on_error=on_error)
        was_busy = self.busy
        self._pending[task.id] = task
        if not was_busy and self.busy:
            self.busy_changed.emit(True)
        self._queue.put(task)
        return task.id

    def cancel(self, task_id: int | None = None) -> None:
        """Stop one job, or every queued and running job when no id is given."""
        for task in list(self._pending.values()):
            if (task_id is None and not task.quiet) or task.id == task_id:
                task.cancel.cancel()

    # --- the worker thread ---

    def _loop(self) -> None:
        try:
            library = self._opener()
        except BaseException as exc:  # noqa: BLE001 - reported to the window, which decides
            self._opened_here.emit(None, exc)
            self._drain(stop_at_close=True)
            return
        self._opened_here.emit(library.directory, None)
        try:
            while (task := self._queue.get()) is not None:
                self._run(library, task)
        finally:
            library.close()
            self._drain(stop_at_close=False)

    def _drain(self, *, stop_at_close: bool) -> None:
        """Answer queued work that will never run, so no caller waits for ever."""
        while True:
            task = self._queue.get() if stop_at_close else self._next_or_none()
            if task is None:
                return
            self._done_here.emit(task, None, JobCancelled("the library is not open"))

    def _next_or_none(self) -> _Task | None:
        while True:
            try:
                task = self._queue.get_nowait()
            except queue.Empty:
                return None
            if task is not None:
                return task

    def _run(self, library: Library, task: _Task) -> None:
        if task.cancel.cancelled:
            self._done_here.emit(task, None, JobCancelled("cancelled before it started"))
            return
        if not task.quiet:
            self.job_started.emit(task.id, task.label)

        def report(progress: Progress) -> None:
            self.job_progress.emit(task.id, progress)

        job = JobContext(task.cancel, None if task.quiet else report)
        try:
            result = task.work(library, job)
        except BaseException as exc:  # noqa: BLE001 - handed to the GUI thread
            self._done_here.emit(task, None, exc)
        else:
            self._done_here.emit(task, result, None)

    # --- back on the GUI thread ---

    def _deliver_open(self, directory: object, error: object) -> None:
        if isinstance(error, BaseException):
            self.open_failed.emit(error)
            return
        if isinstance(directory, Path):
            self.directory = directory
        self.opened.emit(directory)

    def _deliver_done(self, task: object, result: object, error: object) -> None:
        if not isinstance(task, _Task):
            return
        was_busy = self.busy
        self._pending.pop(task.id, None)
        failure = error if isinstance(error, BaseException) else None
        try:
            if self._closed:
                pass
            elif failure is None:
                if task.on_done is not None and _alive(task.on_done):
                    _answer(task.label, task.on_done, result)
            elif task.on_error is not None:
                if _alive(task.on_error):
                    _answer(task.label, task.on_error, failure)
            elif not isinstance(failure, JobCancelled):
                self.failed.emit(task.label, failure)
        finally:
            if not task.quiet:
                self.job_finished.emit(task.id, failure)
                if failure is None:
                    self.changed.emit()
            if was_busy and not self.busy:
                self.busy_changed.emit(False)


def _answer(label: str, callback: Callable[[Any], None], value: object) -> None:
    """Hand an answer to the page that asked; drop it when Qt has deleted part of that page.

    ``_alive`` cannot see a page Qt is half way through deleting: its own object is still
    valid while a child is gone. Such an answer has nowhere to go. Only shiboken's "already
    deleted" error is dropped; anything else is a real bug and goes on.
    """
    try:
        callback(value)
    except RuntimeError as exc:
        if "already deleted" not in str(exc):
            raise
        log.debug("dropped the answer to %r: its page is gone (%s)", label, exc)


def _alive(callback: Callable[..., Any]) -> bool:
    """False when ``callback`` is a method of a widget Qt has already deleted.

    ``functools.partial`` is unwrapped (pages use it to carry a request's generation), so a
    late answer never reaches a deleted page through it.
    """
    while isinstance(callback, partial):
        callback = callback.func
    owner = getattr(callback, "__self__", None)
    return not isinstance(owner, QObject) or bool(shiboken6.isValid(owner))
