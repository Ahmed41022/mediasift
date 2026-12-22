"""Which files are listened to before choosing, how often, and what becomes of failures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import FileRecord, MediaMetadata
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.hashing.sound_quality import (
    BANDS,
    FEATURE_SOUND,
    SOUND_VERSION,
    SoundProfile,
    listen,
)
from mediasift.jobs.context import JobContext
from mediasift.keeper import audio_rules
from mediasift.keeper.audio_rules import ensure_sound_quality
from tests.match.library import Library
from tests.media.audio import CD_RATE, lowpassed, recording, requires_ffmpeg, write_pcm

PROFILE = SoundProfile((-40,) * BANDS, 15_000)


def meta(codec: str, kbit: int, channels: int = 2) -> MediaMetadata:
    extra = {"lossless": codec == "flac", "channels": channels, "sample_rate": 44_100}
    return MediaMetadata(codec=codec, bitrate=kbit * 1000, duration_ms=200_000, extra=extra)


FILES = {
    "true.flac": meta("flac", 900),
    "low.mp3": meta("mp3", 96),
    "lower.opus": meta("opus", 48),
    "mono.mp3": meta("mp3", 64, channels=1),
    "high.mp3": meta("mp3", 320),
    "unread.mp3": None,
}


class Heard:
    """Stands in for :func:`listen`, and remembers what it was given."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.broken: set[str] = set()

    def __call__(
        self,
        path: Path,
        duration: float | None,
        rate: int | None,
        *,
        cancelled: ffmpeg.Cancelled | None = None,
    ) -> SoundProfile:
        assert (duration, rate) == (200.0, 44_100) and cancelled is not None
        self.names.append(path.name)
        if path.name in self.broken:
            raise ReaderError("no sound could be decoded", kind="corrupt")
        return PROFILE

    def take(self) -> set[str]:
        names, self.names = self.names, []
        assert len(names) == len(set(names))
        return set(names)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    opened = Database.open(tmp_path / "library")
    yield opened
    opened.close()


@pytest.fixture
def heard(monkeypatch: pytest.MonkeyPatch) -> Heard:
    fake = Heard()
    monkeypatch.setattr(audio_rules, "listen", fake)
    monkeypatch.setattr(ffmpeg, "available", lambda: True)
    return fake


@pytest.fixture
def records(db: Database, tmp_path: Path) -> dict[str, FileRecord]:
    lib = Library(db)
    root = lib.add_root(tmp_path / "music")
    for name in FILES:
        (root.path / name).write_bytes(name.encode())
    found = lib.index(root)
    _store(db, found)
    return found


def _store(db: Database, records: dict[str, FileRecord]) -> None:
    MetadataRepo(db).put_many(
        MetadataValue(r.id, "audio", 1, known, r.signature.size, r.signature.mtime_ns)
        for name, r in records.items()
        if (known := FILES[name]) is not None
    )


def _run(db: Database, records: dict[str, FileRecord], *groups: tuple[str, ...]) -> int:
    ids = [[records[name].id for name in group] for group in groups]
    return ensure_sound_quality(db, JobContext(), ids, workers=2).issue_count


@pytest.mark.parametrize(
    ("group", "listened"),
    [
        (("true.flac", "low.mp3"), True),
        (("high.mp3", "low.mp3"), True),
        (("mono.mp3", "low.mp3"), True),
        (("low.mp3", "lower.opus"), False),
        (("true.flac", "unread.mp3"), False),
        (("true.flac",), False),
    ],
)
def test_only_groups_whose_numbers_may_lie_are_listened_to(
    db: Database,
    heard: Heard,
    records: dict[str, FileRecord],
    group: tuple[str, ...],
    listened: bool,
) -> None:
    _run(db, records, group)
    assert heard.take() == (set(group) if listened else set())


def test_a_file_is_heard_once_until_it_changes(
    db: Database, heard: Heard, records: dict[str, FileRecord], tmp_path: Path
) -> None:
    groups = (("true.flac", "low.mp3"), ("high.mp3", "low.mp3"), ("lower.opus", "low.mp3"))
    _run(db, records, *groups)
    assert heard.take() == {"true.flac", "low.mp3", "high.mp3"}
    stored = FeaturesRepo(db).get(records["low.mp3"].id, FEATURE_SOUND, SOUND_VERSION)
    assert SoundProfile.from_bytes(stored) == PROFILE
    _run(db, records, *groups)
    assert heard.take() == set()
    changed = tmp_path / "music" / "low.mp3"
    changed.write_bytes(b"another song")
    os.utime(changed, (1, 1))
    [root] = RootsRepo(db).list()
    lib = Library(db)
    lib.refresh(root, ["low.mp3"])
    fresh = lib.records(root)
    _store(db, fresh)
    _run(db, fresh, *groups)
    assert heard.take() == {"low.mp3"}


def test_a_broken_file_is_not_tried_again_and_stops_nothing(
    db: Database, heard: Heard, records: dict[str, FileRecord]
) -> None:
    heard.broken = {"low.mp3"}
    assert _run(db, records, ("true.flac", "low.mp3")) == 1
    assert heard.take() == {"true.flac", "low.mp3"}
    assert _run(db, records, ("true.flac", "low.mp3")) == 0
    assert heard.take() == set()


def test_without_ffmpeg_nothing_is_done(
    db: Database, heard: Heard, records: dict[str, FileRecord], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ffmpeg, "available", lambda: False)
    assert _run(db, records, ("true.flac", "low.mp3")) == 0
    assert heard.take() == set()


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_long_file_is_heard_in_stretches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two stretches when there is sound to the top, three for a cut, all five when in doubt."""
    ffmpeg.configure()
    starts: list[float] = []
    real = ffmpeg.pcm

    def counted(path: Path, *, start: float = 0.0, **options: object) -> object:
        starts.append(start)
        return real(path, start=start, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(ffmpeg, "pcm", counted)
    song = recording(3, 20.0, air=-20)
    whole = write_pcm(tmp_path / "whole.wav", song)
    cut = write_pcm(tmp_path / "cut.wav", lowpassed(song, 15_000))
    mono = write_pcm(tmp_path / "mono.wav", song[:, 0])
    assert listen(whole, 20.0, CD_RATE).wall is None and starts == [10.0, 5.0]
    starts.clear()
    wall = listen(cut).wall  # asks ffprobe for the length
    assert wall is not None and 14_500 < wall < 15_300 and starts == [10.0, 5.0, 15.0]
    starts.clear()
    assert listen(mono, 20.0, CD_RATE).is_mono and len(starts) == 5
    starts.clear()
    # A length that is far too long only means that some stretches are empty.
    late = listen(cut, 60.0, CD_RATE)
    assert late.is_stereo and late.wall is not None and starts[0] == 30.0
