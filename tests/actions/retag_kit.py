"""Songs with tags, covers and chapters, and a library to fix their tags in.

The songs are generated once for the whole test run (``songs``) and copied into each test's own
folder. ID3 tags with frames that ffmpeg would never write are built here by hand.
"""

from __future__ import annotations

import shutil
import struct
from collections.abc import Callable, Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from mediasift.actions.retag import RetagReport, RetagResult, TagEdit, retag_files
from mediasift.core import ffmpeg
from mediasift.core.paths import fs_path
from mediasift.core.types import FileRecord, MediaMetadata
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.jobs.context import JobContext
from mediasift.organize.metadata import ensure_metadata
from mediasift.readers.audio import AudioReader, read_tags
from tests.actions.move_kit import MoveWorld, temp_copies
from tests.actions.test_plan_world import MTIME, stored_files
from tests.media.audio import encode, melody, retag, with_cover, write_wav
from tests.media.ffmpeg_util import run_ffmpeg_with_tags

NAMES = ("song.mp3", "song.flac", "song.m4a", "book.m4b", "song.ogg", "song.opus")
ARABIC = "أم كلثوم"
TAGS = {
    "title": "Old title",
    "artist": "Old artist",
    "album": "Old album",
    "track": "3/12",
    "disc": "1/2",
    "genre": "Rock",
    "date": "2004",
    "composer": "Riyad",
    "copyright": "someone",
}
FREE = {"MYKEY": "my value", "replaygain_track_gain": "-3.10 dB"}
"""Tags of the user's own, which MP4 has no place for."""


def make_songs(folder: Path) -> Path:
    """One tagged song in every format, covers where ffmpeg can write them; ``other.*`` are
    another tune with the same tags."""
    folder.mkdir(parents=True, exist_ok=True)
    cover = folder / "cover.png"
    Image.new("RGB", (32, 32), (200, 30, 30)).save(cover)
    for stem, seed in (("song", 1), ("other", 2)):
        wav = write_wav(folder / f"{stem}.wav", melody(seed, 2.0))
        for ext in (".mp3", ".flac", ".m4a", ".ogg", ".opus"):
            free = {} if ext == ".m4a" else FREE
            plain = encode(wav, folder / f"plain-{stem}{ext}")
            tagged = retag(plain, folder / f"tagged-{stem}{ext}", TAGS | free)
            out = folder / f"{stem}{ext}"
            if ext in (".ogg", ".opus"):
                shutil.copy(tagged, out)
            else:
                _keep_tags_with_cover(tagged, cover, out)
    return folder


def _keep_tags_with_cover(tagged: Path, cover: Path, out: Path) -> None:
    covered = with_cover(tagged, cover, out.with_name(f"covered-{out.name}"))
    free = {} if out.suffix == ".m4a" else FREE
    args = ["-map", "0", "-c", "copy", "-disposition:v", "attached_pic"]
    run_ffmpeg_with_tags(["-i", str(covered), *args], out, TAGS | free)


# --- ID3 by hand ----------------------------------------------------------------------


def text_frame(name: str, text: str, encoding: int = 1) -> tuple[str, bytes]:
    codec = {0: "latin-1", 1: "utf-16", 3: "utf-8"}[encoding]
    return name, bytes([encoding]) + text.encode(codec)


def id3(frames: list[tuple[str, bytes]], version: int = 3, *, padding: int = 0) -> bytes:
    body = b""
    for name, payload in frames:
        size = _syncsafe(len(payload)) if version == 4 else struct.pack(">I", len(payload))
        body += name.encode() + size + b"\0\0" + payload
    body += bytes(padding)
    return b"ID3" + bytes([version, 0, 0]) + _syncsafe(len(body)) + body


def _syncsafe(size: int) -> bytes:
    return bytes([size >> 21 & 127, size >> 14 & 127, size >> 7 & 127, size & 127])


def sound_of(mp3: Path) -> bytes:
    """An MP3 without its ID3v2 tag."""
    data = mp3.read_bytes()
    if data[:3] != b"ID3":
        return data
    a, b, c, d = data[6:10]
    return data[10 + (a << 21 | b << 14 | c << 7 | d) :]


def id3v1(
    title: bytes,
    artist: bytes,
    *,
    year: bytes = b"",
    genre: int = 255,
    track: int = 0,
    comment: bytes = b"",
) -> bytes:
    fields = [title.ljust(30, b"\0"), artist.ljust(30, b"\0"), bytes(30), year.ljust(4, b"\0")]
    return b"TAG" + b"".join(fields) + comment.ljust(29, b"\0") + bytes([track, genre])


# --- other tags and FLAC by hand ------------------------------------------------------


def ape(items: Mapping[str, str]) -> bytes:
    """An APEv2 tag with a header and a footer, as MP3Gain and foobar2000 write it."""
    body = b"".join(
        struct.pack("<II", len(text.encode()), 0) + name.encode() + b"\0" + text.encode()
        for name, text in items.items()
    )

    def end(flags: int) -> bytes:
        return (
            b"APETAGEX" + struct.pack("<IIII", 2000, len(body) + 32, len(items), flags) + bytes(8)
        )

    return end(0xA0000000) + body + end(0x80000000)


def lyrics3(fields: Mapping[str, str]) -> bytes:
    body = b"LYRICSBEGIN" + b"".join(
        name.encode() + b"%05d" % len(text) + text.encode() for name, text in fields.items()
    )
    return body + b"%06d" % len(body) + b"LYRICS200"


def flac(blocks: list[tuple[int, bytes]]) -> bytes:
    """A FLAC file up to where its sound starts."""
    out = b"fLaC"
    for number, (kind, data) in enumerate(blocks, 1):
        out += bytes([kind | (128 if number == len(blocks) else 0)])
        out += len(data).to_bytes(3, "big") + data
    return out


def flac_comments(entries: list[bytes], *, vendor: bytes = b"") -> bytes:
    out = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(entries))
    return out + b"".join(struct.pack("<I", len(entry)) + entry for entry in entries)


def flac_blocks(song: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    """The blocks of a FLAC file, and its sound."""
    blocks, at, last = [], 4, False
    while not last:
        last, kind = song[at] >= 128, song[at] & 127
        size = int.from_bytes(song[at + 1 : at + 4], "big")
        blocks.append((kind, song[at + 4 : at + 4 + size]))
        at += 4 + size
    return blocks, song[at:]


# --- fewer starts of ffmpeg -----------------------------------------------------------

_ANSWERS: dict[tuple[str, bytes], Any] = {}


def remember_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ask ffprobe and ffmpeg about each content once, for tests about the moves and the log.

    The same few songs get the same tags in many of them, and the answers depend on the
    content only. Errors and cancelled calls are never remembered.
    """
    for name in ("probe", "stream_hashes"):
        _remember(monkeypatch, name, getattr(ffmpeg, name))


def _remember(monkeypatch: pytest.MonkeyPatch, name: str, real: Callable[..., Any]) -> None:
    def ask(path: Path, *, cancelled: Any = None, **more: Any) -> Any:
        if not ffmpeg.available() or (cancelled is not None and cancelled()):
            return real(path, cancelled=cancelled, **more)
        with open(fs_path(path), "rb") as file:
            key = (name, sha256(file.read()).digest())
        if key not in _ANSWERS:
            _ANSWERS[key] = real(path, cancelled=cancelled, **more)
        return _ANSWERS[key]

    monkeypatch.setattr(ffmpeg, name, ask)


# --- the library ----------------------------------------------------------------------


class SongWorld(MoveWorld):
    """``MoveWorld`` with real songs and the tag fixer."""

    def __init__(self, folder: Path, songs: Path) -> None:
        super().__init__(folder)
        self.songs = songs

    def put(self, rel: str, source: str | bytes | None = None, *, mtime_ns: int = MTIME) -> Path:
        """Copy a generated song (by default the one of the same format) to ``rel``."""
        if isinstance(source, bytes):
            return self.write(rel, source, mtime_ns=mtime_ns)
        ext = Path(rel).suffix.lower().replace(".m4b", ".m4a")
        source = source or f"song{ext}"
        return self.write(rel, (self.songs / source).read_bytes(), mtime_ns=mtime_ns)

    def edit(self, rel: str, **changes: str | None) -> TagEdit:
        return TagEdit(self.record(rel).id, changes)

    def retag(self, *edits: TagEdit, job: JobContext | None = None) -> RetagReport:
        return retag_files(self.db, edits, job)

    def fix(self, rel: str, **changes: str | None) -> RetagResult:
        """One edit in a session of its own."""
        [result] = self.retag(self.edit(rel, **changes)).results
        return result

    def read_all_metadata(self) -> None:
        ensure_metadata(self.db, JobContext(), [AudioReader()])

    def metadata(self, rel: str) -> MediaMetadata | None:
        return MetadataRepo(self.db).get(self.record(rel).id)

    def full_hash(self, rel: str) -> bytes | None:
        return FeaturesRepo(self.db).get(self.record(rel).id, FEATURE_FULL, FULL_VERSION)

    def tags(self, rel: str) -> dict[str, str]:
        return read_tags(ffmpeg.probe(self.path(rel)))

    def rows(self) -> dict[str, FileRecord]:
        return {
            record.rel_path.as_posix(): record
            for record in FilesRepo(self.db).iter_root(self.root().id)
        }

    def nothing_left_over(self) -> None:
        assert temp_copies(self.folder) == []

    def quarantined(self) -> list[bytes]:
        return [path.read_bytes() for path in stored_files(self.root())]


def everything_but(tags: Mapping[str, str], *names: str) -> dict[str, str]:
    return {name: text for name, text in tags.items() if name not in names}


def times(path: Path) -> int:
    return path.stat().st_mtime_ns
