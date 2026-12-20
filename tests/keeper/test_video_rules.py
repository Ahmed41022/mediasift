"""The video keeper rules and engines on synthetic candidates: no files, no ffmpeg."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper import (
    BitrateRule,
    DurationRule,
    VideoResolutionRule,
    bitrate_text,
    default_engine,
)
from mediasift.keeper.engine import Candidate
from tests.keeper.helpers import ROOT, cand

MBIT = 1_000_000


def video(
    file_id: int,
    *,
    size: tuple[int, int] | None = (1920, 1080),
    bitrate: int | None = 8 * MBIT,
    seconds: float | None = 10.0,
    rel: str = "",
) -> Candidate:
    """A video candidate whose metadata says what is given (None: unknown)."""
    width, height = size if size is not None else (None, None)
    meta = MediaMetadata(
        width=width,
        height=height,
        codec="h264",
        bitrate=bitrate,
        duration_ms=None if seconds is None else round(seconds * 1000),
    )
    return cand(file_id, rel or f"video{file_id}.mp4", meta=meta, media=MediaType.VIDEO)


def keeper(kind: MatchKind, *candidates: Candidate) -> tuple[int, str]:
    chosen = default_engine(kind).choose(candidates)
    return chosen.keeper_id, chosen.reason


def test_higher_resolution_beats_a_higher_bit_rate_and_a_longer_copy() -> None:
    sharp = video(2, size=(1920, 1080), bitrate=4 * MBIT, seconds=10.0)
    fat = video(1, size=(1280, 720), bitrate=16 * MBIT, seconds=10.4)
    assert keeper(MatchKind.SIMILAR_VIDEO, fat, sharp) == (2, "kept: higher resolution (1920×1080)")


def test_at_one_size_the_higher_bit_rate_wins_over_length() -> None:
    rich = video(2, bitrate=12 * MBIT, seconds=10.0)
    long = video(1, bitrate=3 * MBIT, seconds=10.5)
    assert keeper(MatchKind.SIMILAR_VIDEO, long, rich) == (2, "kept: higher bit rate (12.0 Mbit/s)")


def test_a_few_frames_more_is_the_original() -> None:
    trimmed = video(1, seconds=9.9)
    whole = video(2, seconds=10.0)
    assert keeper(MatchKind.SIMILAR_VIDEO, trimmed, whole) == (2, "kept: longer (10.0 s)")


def test_a_remux_is_not_told_apart_by_its_bit_rate() -> None:
    mp4 = video(1, bitrate=8_000_000)
    mkv = video(2, bitrate=8_040_000)
    scores = BitrateRule().score_group([mp4, mkv])
    assert scores[0].value == scores[1].value


def test_unknown_values_and_pictures_are_neutral() -> None:
    unread = video(1, size=None, bitrate=None, seconds=None)
    picture = cand(2, "photo.jpg", meta=MediaMetadata(width=4000, height=3000))
    for rule in (VideoResolutionRule(), BitrateRule(), DurationRule()):
        scores = rule.score_group([unread, picture])
        assert scores[0].value == scores[1].value
        assert (scores[0].reason, scores[1].reason) == ("", "")


def test_a_clip_group_keeps_the_longest_video_whatever_its_quality() -> None:
    long = video(1, size=(640, 360), bitrate=1 * MBIT, seconds=60.0)
    clip = video(2, size=(1920, 1080), bitrate=20 * MBIT, seconds=12.0)
    found, reason = keeper(MatchKind.VIDEO_CLIP, clip, long)
    assert found == 1 and reason.startswith("kept: longer (60.0 s)")


def test_a_read_only_copy_is_kept_first_in_a_video_group() -> None:
    frozen = dataclasses.replace(ROOT, id=2, path=Path("/archive"), read_only=True)
    small = cand(
        1,
        "small.mp4",
        root=frozen,
        meta=MediaMetadata(width=320, height=240, bitrate=MBIT, duration_ms=10_000),
        media=MediaType.VIDEO,
    )
    assert keeper(MatchKind.SIMILAR_VIDEO, small, video(2))[0] == 1


@pytest.mark.parametrize(
    ("bits", "text"),
    [(640_000, "640 kbit/s"), (999_499, "999 kbit/s"), (2_400_000, "2.4 Mbit/s")],
)
def test_bitrate_text(bits: int, text: str) -> None:
    assert bitrate_text(bits) == text
