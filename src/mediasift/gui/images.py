"""Pictures for the window: decoded off the GUI thread and kept in a small cache.

``api.load_image`` needs no open library, so a thread pool decodes; the GUI thread turns the
pixels into a ``QImage`` and keeps the most recently used ones.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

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
    done = Signal(object, object, object)  # key, ImageData or None, error text or None


class _Decode(QRunnable):
    def __init__(self, key: Key, signals: _Signals) -> None:
        super().__init__()
        self._key = key
        self._signals = signals

    def run(self) -> None:
        path, side = self._key
        try:
            image = load_image(Path(path), side)
        except MediaSiftError as exc:
            self._signals.done.emit(self._key, None, describe_error(exc))
        except (OSError, ValueError, MemoryError) as exc:
            self._signals.done.emit(self._key, None, str(exc))
        else:
            self._signals.done.emit(self._key, image, None)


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
        self._signals = _Signals()
        self._signals.done.connect(self._done)
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(max(2, min(4, QThreadPool.globalInstance().maxThreadCount())))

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
        self.pool.start(_Decode(key, self._signals))
        return key

    def forget(self) -> None:
        """Empty the cache, for example after files changed on disk."""
        self._cache.clear()
        self._errors.clear()

    def wait(self, msecs: int = 30_000) -> bool:
        """Wait for decoding to finish (tests and shutting down)."""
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
