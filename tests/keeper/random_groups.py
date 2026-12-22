"""Random groups of every kind, in which every rule has something to say: no files, no database."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mediasift.core.types import MatchKind, MediaMetadata, MediaType, Root
from mediasift.hashing.sound_quality import BANDS, FEATURE_SOUND, SoundProfile
from mediasift.keeper.engine import Candidate
from mediasift.keeper.image_rules import FEATURE_EXPOSURE, FEATURE_SHARPNESS, encode
from mediasift.keeper.video_rules import DETAIL_SCALES, FEATURE_DETAIL, encode_detail
from tests.keeper.helpers import BASE_MTIME_NS, cand

IMAGE_KINDS = (MatchKind.SIMILAR_IMAGE, MatchKind.BURST, MatchKind.EXACT)
VIDEO_KINDS = (MatchKind.SIMILAR_VIDEO, MatchKind.VIDEO_CLIP)

ROOTS = (
    Root(1, Path("/library"), case_sensitive=True),
    Root(2, Path("/best"), case_sensitive=True, prefer_rank=2),
    Root(3, Path("/locked"), case_sensitive=True, read_only=True),
)
FOLDERS = ("", "DCIM/Camera/", "WhatsApp Images/", "Downloads/a/b/", "صور العائلة/", "misc/")
NAMES = (
    "IMG_0001",
    "IMG_0001 (1)",
    "holiday",
    "PTT-20210101-WA0001",
    "copy of x",
    "20210101_101010",
)
TAKEN = datetime(2021, 5, 1, 12, tzinfo=UTC)


def random_group(kind: MatchKind, rng: random.Random) -> list[Candidate]:
    """Two to six files of one group."""
    return [_member(kind, number, rng) for number in range(1, rng.randint(2, 6) + 1)]


def _member(kind: MatchKind, file_id: int, rng: random.Random) -> Candidate:
    # Few files are read-only, or they would settle most groups.
    root = rng.choices(ROOTS, (12, 4, 1))[0]
    make = _picture if kind in IMAGE_KINDS else _video if kind in VIDEO_KINDS else _sound
    media, ending, meta, features = make(rng)
    return cand(
        file_id,
        f"{rng.choice(FOLDERS)}{rng.choice(NAMES)}{ending}",
        root=root,
        meta=meta if rng.random() < 0.95 else None,
        size=rng.randint(10_000, 5_000_000),
        mtime_ns=BASE_MTIME_NS + rng.randint(0, 3) * 10**14,
        inode=rng.choice((0, file_id)),
        nlink=rng.choice((1, 1, 1, 2)),
        media=media,
        features=features,
    )


Made = tuple[MediaType, str, MediaMetadata, dict[str, bytes]]


def _facts(rng: random.Random) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    if rng.random() < 0.6:
        facts["taken_at"] = TAKEN + timedelta(minutes=rng.choice((0, 0, 1)))
    if rng.random() < 0.4:
        facts["camera_make"] = "Maker"
    if rng.random() < 0.3:
        facts |= {"gps_lat": 30.0, "gps_lon": 31.0}
    return facts


def _picture(rng: random.Random) -> Made:
    ending, codec = rng.choice(
        ((".jpg", "JPEG"), (".jpg", "JPEG"), (".heic", "HEIF"), (".dng", "RAW"))
    )
    size = rng.choice(((4000, 3000), (2000, 1500), (1600, 1200)))
    extra: dict[str, Any] = {"has_exif": rng.random() < 0.5}
    if codec == "JPEG":
        extra["jpeg_quality_estimate"] = rng.choice((60, 75, 90, 95))
    features = {
        FEATURE_SHARPNESS: encode(rng.choice((50.0, 200.0, 800.0))),
        FEATURE_EXPOSURE: encode(rng.choice((0.0, 0.05, 0.2))),
    }
    meta = MediaMetadata(width=size[0], height=size[1], codec=codec, extra=extra, **_facts(rng))
    return MediaType.IMAGE, ending, meta, features if rng.random() < 0.9 else {}


def _video(rng: random.Random) -> Made:
    size = rng.choice(((640, 360), (1280, 720), (1920, 1080), (1920, 1080)))
    extra: dict[str, Any] = {
        "fps": rng.choice((30.0, 30.0, 60.0)),
        "has_audio": rng.random() < 0.8,
        "bit_depth": rng.choice((8, 8, 10)),
        "hdr": rng.random() < 0.1,
    }
    meta = MediaMetadata(
        width=size[0],
        height=size[1],
        codec=rng.choice(("h264", "h264", "hevc")),
        bitrate=rng.choice((1, 4, 8, 8, 9, 16)) * 1_000_000,
        duration_ms=rng.choice((10_000, 10_000, 10_200, 11_000)),
        extra=extra,
        **_facts(rng),
    )
    features = {FEATURE_DETAIL: encode_detail([rng.choice((0.1, 0.9))] * len(DETAIL_SCALES))}
    return MediaType.VIDEO, ".mp4", meta, features if rng.random() < 0.3 else {}


def _sound(rng: random.Random) -> Made:
    codec = rng.choice(("flac", "mp3", "mp3", "aac", "opus"))
    extra: dict[str, Any] = {
        "lossless": codec == "flac",
        "has_cover": rng.random() < 0.3,
        "channels": rng.choice((1, 2, 2)),
        "sample_rate": rng.choice((22_050, 44_100, 44_100, 48_000)),
    }
    tags = {
        name: text
        for name, text in {"artist": "فيروز", "title": "زهرة المدائن", "album": "القدس"}.items()
        if rng.random() < 0.6
    }
    meta = MediaMetadata(
        codec=codec,
        bitrate=700_000 if codec == "flac" else rng.choice((96, 128, 320)) * 1000,
        duration_ms=200_000,
        extra=extra,
        **tags,  # type: ignore[arg-type]
    )
    features = {}
    if rng.random() < 0.5:
        end = rng.choice((BANDS, BANDS // 2))
        levels = tuple(-10 - n // 2 if n < end else -98 for n in range(BANDS))
        features[FEATURE_SOUND] = SoundProfile(levels, None, -15).to_bytes()
    ending = "." + {"aac": "m4a"}.get(codec, codec)
    return MediaType.AUDIO, ending, meta, features
