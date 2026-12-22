"""Pictures for the window: decoded off the GUI thread and kept in a small cache.

``api.load_image`` needs no open library, so a pool of plain Python threads decodes; the GUI
thread turns the pixels into a ``QImage`` and keeps the most recently used ones. Frames of a
video for the player (``api.load_video_frame``) go the same way, keyed by their time as well,
and so do the outlines of sounds (``gui.waveforms``): one design for all that the window
decodes to show it (``Loader``).

No Qt object belongs to a decoding thread or to a page's lifetime here: the threads are plain
Python, and they report through one Qt object made once for the whole program. A page (and its
loader) can be deleted while one of its pictures is decoded, for example when the window is
rebuilt in another language; results reach a loader through a weak reference, and a loader
that is gone does not get them. Earlier designs (a pool per loader, then Qt's thread-pool
tasks owned from Python) crashed the interpreter now and then on Linux CI.

Python's cyclic garbage collector runs on whichever thread happens to allocate when it is
due. A widget owned by Python and caught in a reference cycle (a page let go of, a bound
method kept in a dict) is deleted by it, and a decoding thread allocates plenty while ffmpeg
reads a video: Python crashed on Linux when a widget was deleted there. While the window runs,
garbage is therefore collected on the GUI thread only (``collecting_on_this_thread``).
"""

from __future__ import annotations

import gc
import itertools
import os
import threading
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage

from mediasift.api import ImageData, JobCancelled, MediaSiftError, load_image, load_video_frame
from mediasift.gui.common import describe_error

PICTURE = -1
"""The time part of a key that asks for the picture itself (a video's poster), not a frame."""

Key = tuple[str, int, int]  # (path, max side, milliseconds into a video or PICTURE)

Work = Callable[[], object]
"""What a decoding thread does for one key. It must not touch Qt, nor hold a loader or a
widget: the last reference to one must never be let go of on that thread."""

FrameSource = Callable[[Path, float, int], ImageData]
"""Decodes the frame of a video at a time: ``(path, seconds, max side)``. Called on a decoding
thread, so it must not touch Qt; tests give a fake one to see which times were asked for."""

WORKERS = max(2, min(4, os.cpu_count() or 2))


def to_qimage(image: ImageData) -> QImage:
    """A ``QImage`` that owns a copy of the pixels."""
    view = QImage(
        image.rgb, image.width, image.height, image.width * 3, QImage.Format.Format_RGB888
    )
    return view.copy()


class _Signals(QObject):
    done = Signal(
        int, object, object, object
    )  # loader number, key, what was decoded or None, error


_numbers = itertools.count(1)
_loaders: dict[int, weakref.ref[Loader]] = {}
_executor = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="mediasift-pictures")
_pending: set[Future[None]] = set()
_pending_lock = threading.Lock()
_signals: _Signals | None = None


def _reporter() -> _Signals:
    """The program's one reporting object, made on the GUI thread the first time it is needed."""
    global _signals
    if _signals is None:
        _signals = _Signals()
        _signals.done.connect(_deliver)
    return _signals


def _deliver(number: int, key: object, value: object, error: object) -> None:
    ref = _loaders.get(number)
    loader = None if ref is None else ref()
    if loader is None or not shiboken6.isValid(loader):
        _loaders.pop(number, None)
        return
    loader._done(key, value, error)


def _decode(signals: _Signals, number: int, key: Key, work: Work) -> None:
    """Runs on a decoding thread: do the work, report it (or why not) to the GUI thread."""
    try:
        value = work()
    except JobCancelled:
        signals.done.emit(number, key, None, None)
    except MediaSiftError as exc:
        signals.done.emit(number, key, None, describe_error(exc))
    except (OSError, ValueError, MemoryError) as exc:
        signals.done.emit(number, key, None, str(exc))
    else:
        signals.done.emit(number, key, value, None)


def _forget(future: Future[None]) -> None:
    with _pending_lock:
        _pending.discard(future)


class _Collector(QObject):
    """Collects Python's cyclic garbage on a timer of the thread that made it.

    A generation is collected when its count passes the threshold Python itself would use,
    so the work is what automatic collection would do, only on this thread.
    """

    def __init__(self, interval_ms: int) -> None:
        super().__init__()
        self._threshold = gc.get_threshold()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(interval_ms)

    def check(self) -> None:
        generation = -1
        for level, (count, limit) in enumerate(zip(gc.get_count(), self._threshold, strict=True)):
            if count <= limit:
                break
            generation = level
        if generation >= 0:
            gc.collect(generation)

    def stop(self) -> None:
        self._timer.stop()


@contextmanager
def collecting_on_this_thread(interval_ms: int = 500) -> Iterator[None]:
    """Collect garbage only on this (the GUI) thread while the block runs; see above.

    Automatic collection is switched off and comes back as it was afterwards.
    """
    was_enabled = gc.isenabled()
    collector = _Collector(interval_ms)
    gc.disable()
    try:
        yield
    finally:
        collector.stop()
        if was_enabled:
            gc.enable()
        gc.collect()


def wait_for_pictures(msecs: int = 30_000) -> bool:
    """Wait until every picture being decoded is done. False on time-out."""
    with _pending_lock:
        running = set(_pending)
    _done, not_done = wait_for(running, timeout=msecs / 1000)
    return not not_done


class Loader(QObject):
    """Decodes by key off the GUI thread; ``loaded`` or ``failed`` follows each new request.

    A request already in the cache answers at once through ``cached_key``; one already being
    decoded is not decoded twice. Errors are remembered too, so a broken file is read once.
    A kind of loader says what to do for a key (``_work``) and what to keep of the answer
    (``_keep``).
    """

    loaded = Signal(object, object)  # key, what is kept
    failed = Signal(object, str)  # key, message

    def __init__(self, capacity: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self.capacity = capacity
        self._cache: OrderedDict[Key, Any] = OrderedDict()
        self._errors: dict[Key, str] = {}
        self._waiting: set[Key] = set()
        self._signals = _reporter()
        self._number = next(_numbers)
        _loaders[self._number] = weakref.ref(self)

    def _work(self, key: Key) -> Work:
        """What a decoding thread does for ``key``; see ``Work`` for what it may hold."""
        raise NotImplementedError

    def _keep(self, value: object) -> object | None:
        """What goes into the cache, made on the GUI thread; None when ``value`` is no answer."""
        return value

    def error_key(self, key: Key) -> str | None:
        return self._errors.get(key)

    def request_key(self, key: Key) -> Key:
        """Start decoding unless it is cached, failed before or already on its way."""
        if key in self._cache or key in self._errors or key in self._waiting:
            return key
        self._waiting.add(key)
        future = _executor.submit(_decode, self._signals, self._number, key, self._work(key))
        with _pending_lock:
            _pending.add(future)
        future.add_done_callback(_forget)
        return key

    def _cached(self, key: Key) -> Any:
        value = self._cache.get(key)
        if value is not None:
            self._cache.move_to_end(key)
        return value

    def forget(self) -> None:
        """Empty the cache, for example after files changed on disk."""
        self._cache.clear()
        self._errors.clear()

    def wait(self, msecs: int = 30_000) -> bool:
        """Wait for everything being decoded to finish (tests, freeing files, shutting down)."""
        return wait_for_pictures(msecs)

    def is_waiting(self, key: Key) -> bool:
        """True while ``key`` is being decoded."""
        return key in self._waiting

    def _done(self, key: object, value: object, error: object) -> None:
        if not isinstance(key, tuple):
            return
        self._waiting.discard(key)
        if value is None and error is None:
            return  # cancelled: nobody waits for it any more
        kept = None if value is None else self._keep(value)
        if kept is not None:
            self._cache[key] = kept
            self._cache.move_to_end(key)
            while len(self._cache) > self.capacity:
                self._cache.popitem(last=False)
            self.loaded.emit(key, kept)
        else:
            message = error if isinstance(error, str) else "cannot be shown"
            self._errors[key] = message
            self.failed.emit(key, message)


def _picture_work(key: Key, frames: FrameSource) -> ImageData:
    path, side, at = key
    return load_image(Path(path), side) if at == PICTURE else frames(Path(path), at / 1000, side)


class ImageLoader(Loader):
    """Loads pictures by path and size, kept as ``QImage``.

    ``request_frame`` and ``cached_frame`` do the same for a video's frame at a time, decoded
    by ``frames`` (``api.load_video_frame`` unless a test gives another).
    """

    def __init__(
        self,
        capacity: int = 256,
        parent: QObject | None = None,
        *,
        frames: FrameSource = load_video_frame,
    ) -> None:
        super().__init__(capacity, parent)
        self._frames = frames

    def _work(self, key: Key) -> Work:
        return partial(_picture_work, key, self._frames)

    def _keep(self, value: object) -> object | None:
        return to_qimage(value) if isinstance(value, ImageData) else None

    @staticmethod
    def key(path: str | Path, max_side: int) -> Key:
        return (str(path), max_side, PICTURE)

    @staticmethod
    def frame_key(path: str | Path, max_side: int, at: float) -> Key:
        """The key of a video's frame at ``at`` seconds, to the millisecond."""
        return (str(path), max_side, max(0, round(at * 1000)))

    def cached(self, path: str | Path, max_side: int) -> QImage | None:
        """The picture if it is in the cache, marking it recently used."""
        return self.cached_key(self.key(path, max_side))

    def cached_frame(self, path: str | Path, max_side: int, at: float) -> QImage | None:
        """The frame at ``at`` seconds if it is in the cache, marking it recently used."""
        return self.cached_key(self.frame_key(path, max_side, at))

    def cached_key(self, key: Key) -> QImage | None:
        image = self._cached(key)
        return image if isinstance(image, QImage) else None

    def error(self, path: str | Path, max_side: int) -> str | None:
        return self.error_key(self.key(path, max_side))

    def request(self, path: str | Path, max_side: int) -> Key:
        """Start decoding unless it is cached, failed before or already on its way."""
        return self.request_key(self.key(path, max_side))

    def request_frame(self, path: str | Path, max_side: int, at: float) -> Key:
        """Start decoding the frame at ``at`` seconds, as ``request`` does a picture."""
        return self.request_key(self.frame_key(path, max_side, at))
