"""How the server's threads reach the window: ``write`` and ``on_event`` of one server.

The server calls them on its own threads. No Qt object may be owned or let go of there (see
``gui.images``), so what it is given is a plain ``Bridge`` that holds none: it hands a function
to one object made once for the whole program, which lives on the GUI thread and calls it
there. The receiver is held weakly and looked at on the GUI thread only.

Every ``Future`` gets an answer. It is *claimed* by exactly one side: by the library thread
just before the work runs (after which the server waits for it), or by ``refuse`` when it
never will run. A future the server cancelled is claimed too, and its work is dropped.
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from typing import Any, Protocol

from PySide6.QtCore import QObject, Signal, Slot

from mediasift.api import JobCancelled, JobContext, Library

LibraryWork = Callable[[Library], Any]


class Request:
    """One write the server asked for."""

    def __init__(self, work: LibraryWork) -> None:
        self.work = work
        self.future: Future[Any] = Future()
        self._lock = threading.Lock()
        self._claimed = False

    def _claim(self) -> bool:
        """True for the one caller that may now answer the future; False ever after, and
        when the server cancelled it."""
        with self._lock:
            if self._claimed:
                return False
            self._claimed = True
            return self.future.set_running_or_notify_cancel()

    def run(self, library: Library, _job: JobContext) -> None:
        """Do the work, on the library thread, unless it was cancelled or refused."""
        if not self._claim():
            return
        try:
            result = self.work(library)
        except BaseException as exc:  # noqa: BLE001 - the server is told, whatever it was
            self.future.set_exception(exc)
        else:
            self.future.set_result(result)

    def refuse(self, _error: object = None) -> None:
        """Say that it will never run. Nothing happens to one that started."""
        if self._claim():
            self.future.set_exception(JobCancelled("the window did not take the decision"))


class Receiver(Protocol):
    """What a bridge brings its calls to, on the GUI thread."""

    def take(self, bridge: Bridge, request: Request) -> None: ...

    def heard(self, bridge: Bridge, event: str) -> None: ...


class _Post(QObject):
    """Calls a function on the GUI thread."""

    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run)  # queued when emitted on another thread

    @Slot(object)
    def _run(self, function: object) -> None:
        if callable(function):
            function()


_post: _Post | None = None


def _post_office() -> _Post:
    """The one poster, made on the GUI thread by the first bridge and never let go of."""
    global _post
    if _post is None:
        _post = _Post()
    return _post


def _deliver(receiver: weakref.ref[Receiver], bridge: Bridge, request: Request) -> None:
    target = receiver()
    if target is None:
        request.refuse()
    else:
        target.take(bridge, request)


def _announce(receiver: weakref.ref[Receiver], bridge: Bridge, event: str) -> None:
    target = receiver()
    if target is not None:
        target.heard(bridge, event)


class Bridge:
    """The two functions one server is given. Make it on the GUI thread."""

    def __init__(self, receiver: Receiver) -> None:
        self._receiver = weakref.ref(receiver)
        self._call = _post_office().call
        self._lock = threading.Lock()
        self._open: set[Request] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def write(self, work: LibraryWork) -> Future[Any]:
        """Run ``work(library)`` on the window's library thread. From any thread."""
        request = Request(work)
        with self._lock:
            closed = self._closed
            if not closed:
                self._open.add(request)
        if closed:
            request.refuse()
            return request.future
        request.future.add_done_callback(partial(self._forget, request))
        self._call.emit(partial(_deliver, self._receiver, self, request))
        return request.future

    def event(self, name: str) -> None:
        """Something happened at the server. From any thread."""
        self._call.emit(partial(_announce, self._receiver, self, name))

    def close(self) -> None:
        """Refuse what has not started, and everything asked from now on."""
        with self._lock:
            self._closed = True
            waiting = list(self._open)
        for request in waiting:
            request.refuse()

    def _forget(self, request: Request, _future: Future[Any]) -> None:
        with self._lock:
            self._open.discard(request)
