"""Songs with tags, covers and chapters, and a library to fix their tags in.

The songs are generated once for the whole test run (``songs``) and copied into each test's own
folder. ID3 tags with frames that ffmpeg would never write are built here by hand.
"""

from __future__ import annotations

import shutil
import struct
from collections.abc import Mapping
from pathlib import Path

from PIL import Image

from mediasift.actions.retag import RetagReport, RetagResult, TagEdit, retag_files
from mediasift.core import ffmpeg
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


def id3v1(title: bytes, artist: bytes, *, year: bytes = b"", genre: int = 255) -> bytes:
    fields = [title.ljust(30, b"\0"), artist.ljust(30, b"\0"), bytes(30), year.ljust(4, b"\0")]
    return b"TAG" + b"".join(fields) + bytes(30) + bytes([genre])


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
