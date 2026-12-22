"""Plain rows for reports.

Reports sit below the facade, so they define their own input: the facade converts what it
knows into these and the writers never see a database type.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO


@dataclass(frozen=True, slots=True)
class ReportMember:
    """One file of a group. ``path`` is text fit for people (always encodable).

    For video groups: ``role`` is "centre", "copy" or "sound only" (a whole-video copy
    confirmed by its sound alone), or "full video" and "clip"; ``duration`` and the clip's
    ``clip_start`` and ``clip_end`` are seconds. For sound groups: ``role`` is "centre",
    "copy" or "tags only", ``artist``, ``album`` and ``title`` are the tags as written,
    ``bitrate`` is in bits a second and ``note`` says how the file matched. Empty or None for
    other groups.
    """

    path: str
    size: int
    modified: str
    media_type: str
    hardlink_of: str = ""
    role: str = ""
    duration: float | None = None
    clip_start: float | None = None
    clip_end: float | None = None
    artist: str = ""
    album: str = ""
    title: str = ""
    audio_codec: str = ""
    bitrate: int | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class ReportGroup:
    """A set of matching files. ``size`` is the size of one file (the centre's when the
    files differ)."""

    number: int
    kind: str
    size: int
    reclaimable_bytes: int
    members: tuple[ReportMember, ...]


def human_size(size: int) -> str:
    """``1536`` becomes ``1.5 KiB``."""
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


@contextmanager
def atomic_text(path: Path, *, encoding: str, newline: str | None = None) -> Iterator[IO[str]]:
    """Write a new report file at ``path``; an existing file there is never replaced.

    A mistyped path must not cost the user a photo, so the file is created exclusively and
    ``FileExistsError`` tells the caller to pick another name. A report that stops half way
    (full disk, Ctrl+C) removes the partial file it created itself, and nothing else.
    """
    with path.open("x", encoding=encoding, newline=newline) as stream:
        created = os.fstat(stream.fileno())
        try:
            yield stream
        except BaseException:
            stream.close()
            _drop_partial(path, created)
            raise


def _drop_partial(path: Path, created: os.stat_result) -> None:
    """Remove the half-written report, if it is still the file this process created."""
    try:
        now = os.lstat(path)
    except OSError:
        return
    if (now.st_dev, now.st_ino) == (created.st_dev, created.st_ino) and created.st_ino:
        path.unlink()
