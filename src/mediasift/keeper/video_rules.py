"""Keeper rules for videos: the original beats its scaled down, re-encoded and cut copies.

The rules read only the metadata the reader stored (``readers/video.py``), so nothing has to be
decoded for them. What may be removed at all is decided in ``match.decisions``, not here.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper.engine import Candidate, GroupRule, KeeperEngine
from mediasift.keeper.rules import ReadOnlyRule
from mediasift.keeper.values import ValueRule, bitrate_text


def video_engine(
    kind: MatchKind, avoid: GroupRule, common: Sequence[tuple[GroupRule, float]]
) -> KeeperEngine:
    """Quality from metadata, a folder of copies weighing as for pictures, then the rest."""
    quality: list[tuple[GroupRule, float]] = [
        (VideoResolutionRule(), 16.0),
        (BitrateRule(), 8.0),
        (avoid, 12.0),
    ]
    if kind is MatchKind.VIDEO_CLIP:
        return KeeperEngine([*quality, *common], hard=[DurationRule(), ReadOnlyRule()])
    return KeeperEngine([*quality, (DurationRule(), 4.0), *common], hard=[ReadOnlyRule()])


def _video(candidate: Candidate) -> MediaMetadata | None:
    """The stored metadata of a video; None for other media and for videos never read."""
    if candidate.record.media_type is not MediaType.VIDEO:
        return None
    return candidate.metadata


class VideoResolutionRule(ValueRule):
    """More pixels as shown: the original beats copies scaled down for sharing.

    On a log scale rounded to a tenth of a doubling, so a few pixels of padding do not count.
    """

    name = "video_resolution"

    def value(self, candidate: Candidate) -> float | None:
        meta = _video(candidate)
        if meta is None or not meta.width or not meta.height or meta.width < 1 or meta.height < 1:
            return None
        return round(math.log2(meta.width * meta.height), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        meta = _video(candidate)
        assert meta is not None
        return f"higher resolution ({meta.width}×{meta.height})"


class BitrateRule(ValueRule):
    """More bits a second: a re-encoded copy is squeezed harder than its original.

    The whole file's rate, on a log scale rounded to a tenth of a doubling (about 7%), so a
    re-mux into another container, which changes only the overhead, does not count.
    """

    name = "bitrate"

    def value(self, candidate: Candidate) -> float | None:
        meta = _video(candidate)
        if meta is None or meta.bitrate is None or meta.bitrate <= 0:
            return None
        return round(math.log2(meta.bitrate), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        meta = _video(candidate)
        assert meta is not None and meta.bitrate is not None
        return f"higher bit rate ({bitrate_text(meta.bitrate)})"


class DurationRule(ValueRule):
    """Longer: a copy a few frames shorter was trimmed or cut at a keyframe, and the original
    has them all. Counted in tenths of a second, about three frames."""

    name = "duration"

    def value(self, candidate: Candidate) -> float | None:
        meta = _video(candidate)
        if meta is None or meta.duration_ms is None or meta.duration_ms <= 0:
            return None
        return float(round(meta.duration_ms / 100))

    def reason(self, candidate: Candidate, value: float) -> str:
        return f"longer ({value / 10:.1f} s)"
