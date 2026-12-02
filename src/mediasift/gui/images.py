"""Pictures for the window: decoded off the GUI thread and kept in a small cache.

``api.load_image`` needs no open library, so a thread pool decodes; the GUI thread turns the
pixels into a ``QImage`` and keeps the most recently used ones.

The pool and the object decoding threads report through live as long as the program, never
as long as a page: a page (and its loader) can be deleted while one of its pictures is still
being decoded, for example when the window is rebuilt in another language. Results reach a
loader through a weak reference, and a loader that is gone simply does not get them. Letting
each loader own its pool and its reporting object crashed the interpreter once that way.
"""

from __future__ import annotations

import itertools
import weakref
from collections import OrderedDict
from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage

from mediasift.api import ImageData, MediaSiftError, load_image
from mediasift.gui.common import describe_error

Key = tuple[str, int]  # (path, max side)


def to_qimage(image: ImageData) -> QImage:
    """A ``QImage`` that owns a copy of the pixels."""
    view = QImage(
        image.rgb, image.width, image.height, image.width * 3, QImage.Format.Format_RGB888
    )
    return view.copy()


class _Signals(QObject):
    # task number, loader number, key, ImageData or None, error text or None
    done = Signal(int, int, object, object, object)


_numbers = itertools.count(1)
_loaders: dict[int, weakref.ref[ImageLoader]] = {}
# Every task handed to the pool, until its result is delivered: a task with no reference
# left on the Python side can be collected while a thread still runs it.
_running: dict[int, _Decode] = {}
_shared: tuple[QThreadPool, _Signals] | None = None


def _pool_and_signals() -> tuple[QThreadPool, _Signals]:
    """The program's decoding pool and reporting object, made once on the GUI thread."""
    global _shared
    if _shared is None:
        pool = QThreadPool()
        pool.setMaxThreadCount(max(2, min(4, QThreadPool.globalInstance().maxThreadCount())))
        signals = _Signals()
        signals.done.connect(_deliver)
        _shared = (pool, signals)
    return _shared


def _deliver(task: int, number: int, key: object, image: object, error: object) -> None:
    _running.pop(task, None)
    ref = _loaders.get(number)
    loader = None if ref is None else ref()
    if loader is None or not shiboken6.isValid(loader):
        _loaders.pop(number, None)
        return
    loader._done(key, image, error)


class _Decode(QRunnable):
    def __init__(self, task: int, number: int, key: Key, signals: _Signals) -> None:
        super().__init__()
        self.setAutoDelete(False)  # the Python side owns it, through ``_running``
        self._task = task
        self._number = number
        self._key = key
        self._signals = signals

    def run(self) -> None:
        path, side = self._key
        try:
            image = load_image(Path(path), side)
        except MediaSiftError as exc:
            self._signals.done.emit(self._task, self._number, self._key, None, describe_error(exc))
        except (OSError, ValueError, MemoryError) as exc:
            self._signals.done.emit(self._task, self._number, self._key, None, str(exc))
        else:
            self._signals.done.emit(self._task, self._number, self._key, image, None)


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
        self.pool, self._signals = _pool_and_signals()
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
        task = next(_numbers)
        _running[task] = decode = _Decode(task, self._number, key, self._signals)
        self.pool.start(decode)
        return key

    def forget(self) -> None:
        """Empty the cache, for example after files changed on disk."""
        self._cache.clear()
        self._errors.clear()

    def wait(self, msecs: int = 30_000) -> bool:
        """Wait for every picture being decoded to finish (tests and shutting down)."""
        return bool(self.pool.waitForDone(msecs))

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
