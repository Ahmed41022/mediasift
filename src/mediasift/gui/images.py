"""Pictures for the window: decoded off the GUI thread and kept in a small cache.

``api.load_image`` needs no open library, so a pool of plain Python threads decodes; the GUI
thread turns the pixels into a ``QImage`` and keeps the most recently used ones.

No Qt object belongs to a decoding thread or to a page's lifetime here: the threads are plain
Python, and they report through one Qt object made once for the whole program. A page (and its
loader) can be deleted while one of its pictures is decoded, for example when the window is
rebuilt in another language; results reach a loader through a weak reference, and a loader
that is gone does not get them. Earlier designs (a pool per loader, then Qt's thread-pool
tasks owned from Python) crashed the interpreter now and then on Linux CI.
"""

from __future__ import annotations

import itertools
import os
import threading
import weakref
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from mediasift.api import ImageData, MediaSiftError, load_image
from mediasift.gui.common import describe_error

Key = tuple[str, int]  # (path, max side)

WORKERS = max(2, min(4, os.cpu_count() or 2))


def to_qimage(image: ImageData) -> QImage:
    """A ``QImage`` that owns a copy of the pixels."""
    view = QImage(
        image.rgb, image.width, image.height, image.width * 3, QImage.Format.Format_RGB888
    )
    return view.copy()


class _Signals(QObject):
    done = Signal(int, object, object, object)  # loader number, key, ImageData or None, error


_numbers = itertools.count(1)
_loaders: dict[int, weakref.ref[ImageLoader]] = {}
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


def _deliver(number: int, key: object, image: object, error: object) -> None:
    ref = _loaders.get(number)
    loader = None if ref is None else ref()
    if loader is None or not shiboken6.isValid(loader):
        _loaders.pop(number, None)
        return
    loader._done(key, image, error)


def _decode(signals: _Signals, number: int, key: Key) -> None:
    """Runs on a decoding thread: read the picture, report it (or why not) to the GUI thread."""
    path, side = key
    try:
        image = load_image(Path(path), side)
    except MediaSiftError as exc:
        signals.done.emit(number, key, None, describe_error(exc))
    except (OSError, ValueError, MemoryError) as exc:
        signals.done.emit(number, key, None, str(exc))
    else:
        signals.done.emit(number, key, image, None)


def _forget(future: Future[None]) -> None:
    with _pending_lock:
        _pending.discard(future)


def wait_for_pictures(msecs: int = 30_000) -> bool:
    """Wait until every picture being decoded is done. False on time-out."""
    with _pending_lock:
        running = set(_pending)
    _done, not_done = wait_for(running, timeout=msecs / 1000)
    return not not_done


class ImageLoader(QObject):
    """Loads pictures by path and size; ``loaded`` or ``failed`` follows each new request.

    A request already in the cache answers at once through ``cached``; one already being
    decoded is not decoded twice. Errors are remembered too, so a broken file is read once.
    """

    loaded = Signal(object, object)  # key, QImage
    failed = Signal(object, str)  # key, message

    def __init__(self, capacity: int = 256, parent: QObject | None = None) -> None:
        super().__init__(parent)
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self.capacity = capacity
        self._cache: OrderedDict[Key, QImage] = OrderedDict()
        self._errors: dict[Key, str] = {}
        self._waiting: set[Key] = set()
        self._signals = _reporter()
        self._number = next(_numbers)
        _loaders[self._number] = weakref.ref(self)

    @staticmethod
    def key(path: str | Path, max_side: int) -> Key:
        return (str(path), max_side)

    def cached(self, path: str | Path, max_side: int) -> QImage | None:
        """The picture if it is in the cache, marking it recently used."""
        key = self.key(path, max_side)
        image = self._cache.get(key)
        if image is not None:
            self._cache.move_to_end(key)
        return image

    def error(self, path: str | Path, max_side: int) -> str | None:
        return self._errors.get(self.key(path, max_side))

    def request(self, path: str | Path, max_side: int) -> Key:
        """Start decoding unless it is cached, failed before or already on its way."""
        key = self.key(path, max_side)
        if key in self._cache or key in self._errors or key in self._waiting:
            return key
        self._waiting.add(key)
        future = _executor.submit(_decode, self._signals, self._number, key)
        with _pending_lock:
            _pending.add(future)
        future.add_done_callback(_forget)
        return key

    def forget(self) -> None:
        """Empty the cache, for example after files changed on disk."""
        self._cache.clear()
        self._errors.clear()

    def wait(self, msecs: int = 30_000) -> bool:
        """Wait for every picture being decoded to finish (tests and shutting down)."""
        return wait_for_pictures(msecs)

    def _done(self, key: object, image: object, error: object) -> None:
        if not isinstance(key, tuple):
            return
        self._waiting.discard(key)
        if isinstance(image, ImageData):
            converted = to_qimage(image)
            self._cache[key] = converted
            self._cache.move_to_end(key)
            while len(self._cache) > self.capacity:
                self._cache.popitem(last=False)
            self.loaded.emit(key, converted)
        else:
            message = error if isinstance(error, str) else "cannot be shown"
            self._errors[key] = message
            self.failed.emit(key, message)
