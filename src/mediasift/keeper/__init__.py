"""Suggesting which file to keep.

``default_engine`` gives the built-in rule set for a kind of group. Rule sets the user can
edit come later; they will build a ``KeeperEngine`` from the same rules with other weights.

The video rules live here, beside the engines that use them: they read only the metadata the
video reader stored (``readers/video.py``), so they need nothing decoded.
"""

from __future__ import annotations

import math

from mediasift.core.config import KeeperSettings
from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper.engine import Candidate, GroupRule, KeeperChoice, KeeperEngine
from mediasift.keeper.image_rules import (
    BytesPerPixelRule,
    ExposureRule,
    FormatRule,
    JpegQualityRule,
    MetadataRule,
    ResolutionRule,
    SharpnessRule,
    _ValueRule,
)
from mediasift.keeper.rules import (
    HardLinkRule,
    NameRule,
    OldestRule,
    ReadOnlyRule,
    RootRankRule,
    ShallowPathRule,
    folder_rules,
)

__all__ = [
    "BitrateRule",
    "DurationRule",
    "KeeperChoice",
    "KeeperEngine",
    "VideoResolutionRule",
    "bitrate_text",
    "default_engine",
]

VIDEO_KINDS = frozenset({MatchKind.SIMILAR_VIDEO, MatchKind.VIDEO_CLIP})


def default_engine(kind: MatchKind, settings: KeeperSettings | None = None) -> KeeperEngine:
    """The built-in rules for a kind of group.

    Exact copies have the same content, so only where they are and what they are called
    matters, and a file in a folder of copies is never kept over one elsewhere (a hard rule).
    Similar pictures differ in quality, which comes first; a folder of copies only weighs
    heavily there, so that the one full-size original is not lost because it sits in Downloads.
    Still, avoided plus preferred folder outweigh every other rule that is not about the
    picture, so of two equally good pictures one in a folder of copies never beats one in a
    preferred folder. In both, a file in a read-only folder is kept first: it cannot be
    removed anyway.

    Videos are ranked like similar pictures, by what their metadata says about quality:
    resolution first, then bit rate, then length (weights 16, 8 and 4, so each outweighs the
    ones after it together). In a clip group the longest video is kept before anything else
    (a hard rule): the clips are parts of it. ``match.decisions`` holds the long video as the
    keeper of a clip group whatever the engine says; the hard rule makes the engine's own
    ranking agree.
    """
    avoid, prefer = folder_rules(settings)
    common: list[tuple[GroupRule, float]] = [
        (prefer, 8.0),
        (RootRankRule(), 6.0),
        (HardLinkRule(), 5.0),
        (NameRule(), 4.0),
        (OldestRule(), 2.0),
        (ShallowPathRule(), 1.0),
    ]
    if kind is MatchKind.EXACT:
        return KeeperEngine(common, hard=[ReadOnlyRule(), avoid])
    if kind in VIDEO_KINDS:
        return _video_engine(kind, avoid, common)
    pictures: list[tuple[GroupRule, float]] = [
        (ResolutionRule(), 12.0),
        (JpegQualityRule(), 8.0),
        (SharpnessRule(), 6.0),
        (MetadataRule(), 5.0),
        (avoid, 12.0),
        (BytesPerPixelRule(), 2.0),
        (ExposureRule(), 2.0),
        (FormatRule(), 1.0),
    ]
    return KeeperEngine(pictures + common, hard=[ReadOnlyRule()])


def _video_engine(
    kind: MatchKind, avoid: GroupRule, common: list[tuple[GroupRule, float]]
) -> KeeperEngine:
    """Quality from metadata, a folder of copies weighing as for pictures, then the rest."""
    quality: list[tuple[GroupRule, float]] = [
        (VideoResolutionRule(), 16.0),
        (BitrateRule(), 8.0),
        (avoid, 12.0),
    ]
    if kind is MatchKind.VIDEO_CLIP:
        return KeeperEngine(quality + common, hard=[DurationRule(), ReadOnlyRule()])
    return KeeperEngine([*quality, (DurationRule(), 4.0), *common], hard=[ReadOnlyRule()])


# --------------------------------------------------------------------------- video rules


def _video(candidate: Candidate) -> MediaMetadata | None:
    """The stored metadata of a video; None for other media and for videos never read."""
    if candidate.record.media_type is not MediaType.VIDEO:
        return None
    return candidate.metadata


class VideoResolutionRule(_ValueRule):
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


class BitrateRule(_ValueRule):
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


class DurationRule(_ValueRule):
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


def bitrate_text(bits_per_second: int) -> str:
    """``2.4 Mbit/s``, or ``640 kbit/s`` below a megabit."""
    if bits_per_second >= 1_000_000:
        return f"{bits_per_second / 1_000_000:.1f} Mbit/s"
    return f"{round(bits_per_second / 1000)} kbit/s"
