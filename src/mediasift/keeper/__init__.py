"""Suggesting which file to keep.

``built_in_engine`` holds the built-in rules of a kind of group; ``default_engine`` gives them
with what the user changed about them (``ruleset``).

The rules of each media live in ``image_rules``, ``video_rules`` and ``audio_rules``, those every
kind shares in ``rules``. What may be removed at all is not decided here but in
``match.decisions``.
"""

from __future__ import annotations

from mediasift.core.config import KeeperSettings
from mediasift.core.types import MatchKind
from mediasift.keeper.audio_rules import (
    MP3_EQUIVALENT,
    LosslessRule,
    SoundQualityRule,
    SoundTagsRule,
    VoiceNameRule,
    codec_text,
    sound_engine,
)
from mediasift.keeper.engine import GroupRule, KeeperChoice, KeeperEngine
from mediasift.keeper.image_rules import (
    BytesPerPixelRule,
    ExposureRule,
    FormatRule,
    JpegQualityRule,
    LesserCopyRule,
    MetadataRule,
    ResolutionRule,
    SharpnessRule,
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
from mediasift.keeper.ruleset import RuleChanges, RuleSet, RuleStore
from mediasift.keeper.values import bitrate_text
from mediasift.keeper.video_rules import (
    H264_EQUIVALENT,
    BitrateRule,
    ColourRule,
    DurationRule,
    FrameRateRule,
    LargerPictureRule,
    MoreBitsRule,
    SoundTrackRule,
    VideoFactsRule,
    VideoLengthRule,
    VideoResolutionRule,
    ensure_detail_features,
    video_engine,
)

__all__ = [
    "H264_EQUIVALENT",
    "MP3_EQUIVALENT",
    "BitrateRule",
    "ColourRule",
    "DurationRule",
    "FrameRateRule",
    "KeeperChoice",
    "KeeperEngine",
    "LargerPictureRule",
    "LosslessRule",
    "MoreBitsRule",
    "RuleChanges",
    "RuleSet",
    "RuleStore",
    "SoundQualityRule",
    "SoundTagsRule",
    "SoundTrackRule",
    "VideoFactsRule",
    "VideoLengthRule",
    "VideoResolutionRule",
    "VoiceNameRule",
    "bitrate_text",
    "built_in_engine",
    "codec_text",
    "default_engine",
    "ensure_detail_features",
]

VIDEO_KINDS = frozenset({MatchKind.SIMILAR_VIDEO, MatchKind.VIDEO_CLIP})


def default_engine(
    kind: MatchKind,
    settings: KeeperSettings | None = None,
    changes: RuleChanges | None = None,
) -> KeeperEngine:
    """The rules for a kind of group: the built-in ones, with what the user changed."""
    return RuleSet(kind, built_in_engine, settings, changes).engine()


def built_in_engine(kind: MatchKind, settings: KeeperSettings | None = None) -> KeeperEngine:
    """The built-in rules for a kind of group.

    Exact copies have the same content, so only where they are and what they are called
    matters, and a file in a folder of copies is never kept over one elsewhere (a hard rule).
    Similar pictures differ in quality, which comes first; a folder of copies only weighs
    heavily there, so that the one full-size original is not lost because it sits in Downloads.
    Still, avoided plus preferred folder outweigh every other rule that is not about the
    picture, so of two equally good pictures one in a folder of copies never beats one in a
    preferred folder. In both, a file in a read-only folder is kept first: it cannot be
    removed anyway. A similar picture that another one beats in what is known about the picture
    itself is ranked below it wherever either lies (a hard rule, ``LesserCopyRule``).

    Videos are ranked by quality before anything else, each rule before everything after it (hard
    rules): having the sound; a larger picture; twice the frames a second; HDR or 10-bit colour;
    clearly more bits, made comparable across codecs; the camera's facts (camera, place, date);
    clearly longer (half a second). A larger picture or more frames count only as far as the bits
    carry them, and files that are nearly equal by one rule are left to the next, so the facts
    choose between a phone's HEVC original and an H.264 export of about the same worth. When all of
    that is equal, the larger picture and then the higher rate win by any clear margin. Only then
    do the folder, the exact length and the rules every kind shares weigh in. In a clip group the
    longest video is kept before anything else: the clips are parts of it. ``match.decisions``
    holds the long video as the keeper of a clip group whatever the engine says; the hard rule
    makes the engine's own ranking agree.

    Copies of one recording are ranked by lossless, then sound quality, then usable tags and a
    cover, each before everything after it (hard rules), and only then by the rules every kind
    shares. A file whose numbers promise more than another copy shows it to have (a FLAC made
    from a low MP3, a mono or low-rate copy) counts for what is left; that needs
    ``audio_rules.ensure_sound_quality`` to have listened to the files, and without it only the
    numbers are compared. Copies of a voice note are ranked like exact copies: converting a
    note does not make it better, so its original name and its date say more than its format.
    """
    avoid, prefer = folder_rules(settings)
    common: list[tuple[GroupRule, float]] = [
        (prefer, 8.0),
        (RootRankRule(), 6.0),
        (HardLinkRule(), 5.0),
        # Twice as heavy for voice notes: a recorder's name before a chosen one, both beside a
        # "copy (1)", must still outweigh the date and the path.
        (VoiceNameRule(), 8.0) if kind is MatchKind.VOICE_NOTE else (NameRule(), 4.0),
        (OldestRule(), 2.0),
        (ShallowPathRule(), 1.0),
    ]
    if kind in (MatchKind.EXACT, MatchKind.VOICE_NOTE):
        return KeeperEngine(common, hard=[ReadOnlyRule(), avoid])
    if kind in VIDEO_KINDS:
        return video_engine(kind, avoid, common)
    if kind in (MatchKind.SIMILAR_AUDIO, MatchKind.AUDIO_TAGS):
        return sound_engine(avoid, common)
    # The frames of a burst are different shots: their fine detail does not compare.
    same_shot = kind is not MatchKind.BURST
    pictures: list[tuple[GroupRule, float]] = [
        (ResolutionRule(detail=same_shot), 12.0),
        (JpegQualityRule(), 8.0),
        (SharpnessRule(), 6.0),
        (MetadataRule(), 5.0),
        (avoid, 12.0),
        (BytesPerPixelRule(), 2.0),
        (ExposureRule(), 2.0),
        (FormatRule(), 1.0),
    ]
    hard = [ReadOnlyRule(), LesserCopyRule(detail=same_shot)]
    return KeeperEngine(pictures + common, hard=hard)
