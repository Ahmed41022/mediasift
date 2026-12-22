"""A copy of a video that has something the kept one lacks is left to the user."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from mediasift.core.types import Choice, MatchKind, MediaMetadata
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.jobs.context import JobContext
from mediasift.match.decisions import (
    LARGER_VIDEO_REASON,
    LONGER_VIDEO_REASON,
    MORE_SOUND_REASON,
    suggest_keepers,
)
from tests.match.library import Library
from tests.match.test_pair_suggestions import PickByName, decided, store

KIND = MatchKind.SIMILAR_VIDEO


def video(
    size: tuple[int, int] | None = (1280, 720),
    seconds: float | None = 60.0,
    sound: bool | None = True,
) -> MediaMetadata:
    width, height = size or (None, None)
    return MediaMetadata(
        width=width,
        height=height,
        codec="h264",
        duration_ms=None if seconds is None else round(seconds * 1000),
        extra={} if sound is None else {"has_audio": sound},
    )


def outcome(
    lib: Library, folder: Path, kept: MediaMetadata | None, other: MediaMetadata | None
) -> tuple[Choice, str]:
    """What is suggested for ``other`` when the rules keep ``kept``."""

    specs: Mapping[str, MediaMetadata | None] = {"kept.mp4": kept, "other.mp4": other}
    root = lib.add_root(folder)
    for name in specs:
        (root.path / name).write_bytes(name.encode())
    records = lib.index(root)
    MetadataRepo(lib.db).put_many(
        MetadataValue(
            records[name].id,
            "video",
            1,
            meta,
            records[name].signature.size,
            records[name].signature.mtime_ns,
        )
        for name, meta in specs.items()
        if meta is not None
    )
    group = store(lib, KIND, list(records.values()))
    suggest_keepers(lib.db, KIND, JobContext(), engine=PickByName("kept.mp4"))
    found = decided(lib, group)
    assert found["kept.mp4"][0] is Choice.KEEP
    return found["other.mp4"]


GONE = (Choice.REMOVE, "duplicate of kept.mp4")


@pytest.mark.parametrize(
    ("kept", "other", "reason"),
    [
        (video(sound=False), video(), MORE_SOUND_REASON),
        (video(seconds=60.0), video(seconds=61.5), LONGER_VIDEO_REASON),
        (video(), video((1920, 1080), sound=False), LARGER_VIDEO_REASON),
    ],
)
def test_what_only_the_other_copy_has_is_never_removed(
    lib: Library, tmp_path: Path, kept: MediaMetadata, other: MediaMetadata, reason: str
) -> None:
    assert outcome(lib, tmp_path / "v", kept, other) == (Choice.UNDECIDED, reason)


@pytest.mark.parametrize(
    ("kept", "other"),
    [
        (video(), video(sound=False)),  # it lacks something itself
        (video(seconds=60.0), video(seconds=60.5)),  # padding at the end
        (video(), video((1280, 960), sound=False)),  # only black bars above and below
        (video(), video((1920, 1080))),  # enlarged: the rules saw to that
        (video(None, None, None), video()),  # the kept one was never read
        (video(), None),
        (None, video()),
    ],
)
def test_ordinary_copies_go(
    lib: Library, tmp_path: Path, kept: MediaMetadata | None, other: MediaMetadata | None
) -> None:
    assert outcome(lib, tmp_path / "v", kept, other) == GONE
