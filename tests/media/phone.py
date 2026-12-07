"""Phone pairs: Live Photos and edited copies, as a phone or an export leaves them.

``live_photo`` makes a real one: a JPEG still and a 2 s QuickTime movie made with ffmpeg
(mark those tests with :data:`requires_ffmpeg`), optionally tagged with Apple's content
identifier. ``fake_live_photo`` needs no ffmpeg: the movie is a few deterministic bytes, for
tests in which nothing reads it (scanning, exact matching and planning go by names and hashes).
``edited_pair`` writes an original and its edited copy under Apple's or Google's names.
``PhonePair.copy_to`` copies a whole pair to another folder, keeping contents and times.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from tests.media.ffmpeg_util import requires_ffmpeg
from tests.media.images import scene, to_bytes
from tests.media.video import make_video, tagged

__all__ = [
    "MTIME_NS",
    "PhonePair",
    "edited_pair",
    "fake_live_photo",
    "fake_movie",
    "live_photo",
    "requires_ffmpeg",
    "still_bytes",
]

MTIME_NS = 1_600_000_000 * 10**9
STILL_SIZE = (96, 72)


@dataclass(frozen=True, slots=True)
class PhonePair:
    """Two files of one moment: ``first`` the still or the original, ``second`` the movie or
    the edited copy."""

    first: Path
    second: Path

    @property
    def files(self) -> tuple[Path, Path]:
        return self.first, self.second

    def copy_to(self, folder: Path) -> PhonePair:
        """The same pair in ``folder``: same names, contents and modified times."""
        folder.mkdir(parents=True, exist_ok=True)
        copies = []
        for path in self.files:
            target = folder / path.name
            shutil.copy2(path, target)
            copies.append(target)
        return PhonePair(copies[0], copies[1])


def still_bytes(seed: int) -> bytes:
    """A small JPEG of a generated scene; the same seed gives the same bytes."""
    return to_bytes(scene(seed, STILL_SIZE), "JPEG", quality=90)


def fake_movie(seed: int, size: int = 4096) -> bytes:
    """Bytes standing in for a movie: a QuickTime ``ftyp`` box, then noise from ``seed``."""
    noise = b"".join(
        hashlib.blake2b(f"{seed}:{n}".encode(), digest_size=64).digest()
        for n in range(size // 64 + 1)
    )
    return (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  " + noise)[:size]


def fake_live_photo(
    folder: Path,
    stem: str = "IMG_0001",
    *,
    seed: int = 1,
    still_ext: str = ".JPG",
    motion_ext: str = ".MOV",
) -> PhonePair:
    """A Live Photo whose movie is not a movie: for tests that never read it."""
    still = _write(folder / f"{stem}{still_ext}", still_bytes(seed))
    motion = _write(folder / f"{stem}{motion_ext}", fake_movie(seed))
    return PhonePair(still, motion)


def live_photo(
    folder: Path,
    stem: str = "IMG_0001",
    *,
    seed: int = 1,
    duration: float = 2.0,
    identifier: str | None = None,
    still_ext: str = ".JPG",
) -> PhonePair:
    """A Live Photo with a real movie (ffmpeg), tagged with ``identifier`` when given."""
    still = _write(folder / f"{stem}{still_ext}", still_bytes(seed))
    motion = folder / f"{stem}.MOV"
    if identifier is None:
        make_video(motion, duration=duration, seed=seed, audio=False)
    else:
        plain = make_video(folder / f".{stem}-plain.mov", duration=duration, seed=seed, audio=False)
        tagged(plain, motion, {"com.apple.quicktime.content.identifier": identifier})
        plain.unlink()
    os.utime(motion, ns=(MTIME_NS, MTIME_NS))
    return PhonePair(still, motion)


def edited_pair(
    folder: Path,
    number: int = 1234,
    *,
    style: str = "apple",
    seed: int = 7,
    original_ext: str = ".JPG",
    edited_ext: str = ".JPG",
) -> PhonePair:
    """An original and its edited copy (a different picture), named as ``style`` does it.

    ``apple``: ``IMG_1234`` and ``IMG_E1234``; ``google``: ``IMG_1234`` and
    ``IMG_1234-edited``.
    """
    if style == "apple":
        edited_stem = f"IMG_E{number}"
    elif style == "google":
        edited_stem = f"IMG_{number}-edited"
    else:
        raise ValueError(f"unknown style {style!r}")
    original = _write(folder / f"IMG_{number}{original_ext}", still_bytes(seed))
    edited = _write(folder / f"{edited_stem}{edited_ext}", still_bytes(seed + 1000))
    return PhonePair(original, edited)


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(MTIME_NS, MTIME_NS))
    return path
