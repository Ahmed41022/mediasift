"""Reduced pictures of the files of a group, as JPEG, with a small cache in memory.

Decoding runs on the thread that answers the phone, a few at a time: a page of sixty pictures
must not take every core and gigabytes of memory from the PC. A picture whose phone has gone on
meanwhile is not decoded at all.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from mediasift.api import MemberInfo, load_jpeg, video_info
from mediasift.core.paths import fs_path
from mediasift.web.errors import Dropped, Refused

log = logging.getLogger(__name__)

SIDES = (320, 1600)
AT_ONCE = 3
CACHE_BYTES = 32 * 1024 * 1024
LONGEST_VIDEO = 24 * 3600.0
"""Seconds. The limit for the time of a picture in a video whose length nobody knows."""

_Key = tuple[str, int, int, int, int | None]


class Pictures:
    """Makes and keeps the pictures. For any thread."""

    def __init__(
        self, patience: float, stopping: threading.Event, *, room: int = CACHE_BYTES
    ) -> None:
        self._patience = patience
        self._stopping = stopping
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._lock = threading.Lock()
        self._room = room
        self._kept: OrderedDict[_Key, bytes] = OrderedDict()
        self._bytes = 0

    def jpeg(
        self, member: MemberInfo, side: int, at: float | None, gone: Callable[[], bool]
    ) -> bytes:
        """The picture of ``member``, or of a video ``at`` a time.

        Raises ``Refused``: ``bad_request`` for a time that is not in the video, ``no_picture``
        when there is none or the file is damaged, ``busy`` when others wait already.
        """
        if at is not None and (
            member.media_type != "video" or (member.duration is not None and at > member.duration)
        ):
            raise Refused("bad_request")
        key = _key(member.path, side, at)
        kept = self._find(key)
        if kept is not None:
            return kept
        self._take_slot()
        try:
            if gone() or self._stopping.is_set():
                raise Dropped
            made = self._find(key) or _make(member, side, at)
        finally:
            self._slots.release()
        self._keep(key, made)
        return made

    def _take_slot(self) -> None:
        ends = time.monotonic() + self._patience
        while not self._slots.acquire(timeout=0.1):
            if self._stopping.is_set():
                raise Dropped
            if time.monotonic() >= ends:
                raise Refused("busy")

    def _find(self, key: _Key) -> bytes | None:
        with self._lock:
            found = self._kept.get(key)
            if found is not None:
                self._kept.move_to_end(key)
            return found

    def _keep(self, key: _Key, picture: bytes) -> None:
        with self._lock:
            self._bytes += len(picture) - len(self._kept.pop(key, b""))
            self._kept[key] = picture
            while self._bytes > self._room:
                _, oldest = self._kept.popitem(last=False)
                self._bytes -= len(oldest)


def _key(path: Path, side: int, at: float | None) -> _Key:
    """Names a picture. A file that changed on the disk is another picture."""
    try:
        now = Path(fs_path(path)).stat()
    except (OSError, ValueError):
        raise Refused("no_picture") from None
    moment = None if at is None else round(at * 1000)
    return str(path), now.st_mtime_ns, now.st_size, side, moment


def _make(member: MemberInfo, side: int, at: float | None) -> bytes:
    try:
        if at is not None and member.duration is None:
            length = video_info(member.path).duration
            if at > (LONGEST_VIDEO if length is None else length):
                raise Refused("bad_request")
        return load_jpeg(member.path, side, at)
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever a damaged file does, it has no picture
        log.debug("no picture for a phone: %s", type(exc).__name__)
        raise Refused("no_picture") from None
