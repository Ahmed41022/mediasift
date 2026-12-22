"""Outlines of sound files for the A/B player, decoded like the window's pictures.

The same loader design as for pictures (``gui.images``): plain decoding threads, results by
weak reference. One difference: a long recording takes seconds to decode and keeps its file
open meanwhile, so what is no longer wanted can be cancelled.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QObject

from mediasift.api import JobCancelled, Waveform, load_waveform
from mediasift.gui.images import PICTURE, Key, Loader, Work, wait_for_pictures
from mediasift.gui.sound import wait_for_sounds

POINTS = 1600
"""Parts of an outline: about one for each pixel of a wide window."""
WAVEFORM_CACHE = 48


def let_go_of_files(seconds: float = 5.0) -> bool:
    """Wait until no sound is played and no picture or sound is decoded, so that Windows lets
    the files be moved. For a worker's job, about to move them: never waits in the window.
    False when something still reads after ``seconds``; moving a file then says so itself."""
    quiet = wait_for_sounds(seconds)
    return wait_for_pictures(round(seconds * 1000)) and quiet


class WaveformSource(Protocol):
    """``api.load_waveform``. Called on a decoding thread: it must not touch Qt."""

    def __call__(self, path: Path, points: int, *, cancelled: Callable[[], bool]) -> Waveform: ...


def _outline(key: Key, source: WaveformSource, unwanted: threading.Event) -> Waveform:
    if unwanted.is_set():
        raise JobCancelled("the waveform is not wanted any more")
    return source(Path(key[0]), key[1], cancelled=unwanted.is_set)


class WaveformLoader(Loader):
    """``request`` a waveform by path; ``loaded`` or ``failed`` follows, unless ``cancel``."""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        source: WaveformSource = load_waveform,
        capacity: int = WAVEFORM_CACHE,
    ) -> None:
        super().__init__(capacity, parent)
        self._source = source
        self._unwanted: dict[Key, threading.Event] = {}

    @staticmethod
    def key(path: str | Path) -> Key:
        return (str(path), POINTS, PICTURE)

    def cached(self, path: str | Path) -> Waveform | None:
        found = self._cached(self.key(path))
        return found if isinstance(found, Waveform) else None

    def error(self, path: str | Path) -> str | None:
        return self.error_key(self.key(path))

    def request(self, path: str | Path) -> Key:
        return self.request_key(self.key(path))

    def cancel(self) -> None:
        """Stop decoding: nothing asked for so far is wanted. What is cached stays."""
        for unwanted in self._unwanted.values():
            unwanted.set()
        self._unwanted.clear()
        self._waiting.clear()

    def _work(self, key: Key) -> Work:
        unwanted = threading.Event()
        self._unwanted[key] = unwanted
        return partial(_outline, key, self._source, unwanted)

    def _keep(self, value: object) -> object | None:
        return value if isinstance(value, Waveform) else None

    def _done(self, key: object, value: object, error: object) -> None:
        if isinstance(key, tuple) and (value is not None or error is not None):
            self._unwanted.pop(key, None)
        super()._done(key, value, error)
