"""Suggesting which file to keep.

``default_engine`` gives the built-in rule set for a kind of group. Rule sets the user can
edit come later; they will build a ``KeeperEngine`` from the same rules with other weights.

The video and sound rules live here, beside the engines that use them: they read only the
metadata the readers stored (``readers/video.py``, ``readers/audio.py``), so they need nothing
decoded. What may be removed at all is not decided here but in ``match.decisions``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from mediasift.core.config import KeeperSettings
from mediasift.core.types import MatchKind, MediaMetadata, MediaType, RuleScore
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
from mediasift.match.voice import looks_like_voice_note

__all__ = [
    "MP3_EQUIVALENT",
    "BitrateRule",
    "DurationRule",
    "KeeperChoice",
    "KeeperEngine",
    "LosslessRule",
    "SoundQualityRule",
    "SoundTagsRule",
    "VideoResolutionRule",
    "VoiceNameRule",
    "bitrate_text",
    "codec_text",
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

    Copies of one recording are ranked by lossless, then sound quality, then tags and a cover,
    each before everything after it (hard rules), and only then by the rules every kind
    shares. Copies of a voice note are ranked like exact copies: converting a note does not
    make it better, so its original name and its date say more than its format.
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
        return _video_engine(kind, avoid, common)
    if kind in (MatchKind.SIMILAR_AUDIO, MatchKind.AUDIO_TAGS):
        quality = [ReadOnlyRule(), LosslessRule(), SoundQualityRule(), SoundTagsRule()]
        return KeeperEngine([(avoid, 12.0), *common], hard=quality)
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


# --------------------------------------------------------------------------- sound rules

FULL_RATE = 22_050
"""Samples a second below which a lossless file is a telephone or dictation recording, or a
copy reduced to that: it has lost the upper part of the sound like any lossy copy."""

MP3_EQUIVALENT: Mapping[str, float] = MappingProxyType(
    {
        "opus": 1.5,
        "aac": 1.3,
        "vorbis": 1.3,
        "wmapro": 1.3,
        "mp3": 1.0,
        "wmav2": 1.0,
        "wmav1": 0.9,
        "ac3": 0.7,
        "mp2": 0.7,
        # 8-bit telephone and simple difference codes: many bits for a rough sound.
        "pcm_mulaw": 0.5,
        "pcm_alaw": 0.5,
        "adpcm_ms": 0.5,
        "adpcm_ima_wav": 0.5,
    }
)
"""What a bit of each codec is worth in bits of MP3, so that rates of different codecs compare:
Opus at 128 kbit/s counts as 192, more than an MP3 at 160. Rough on purpose, from the usual
outcome of public listening tests around 100 kbit/s, where newer codecs sound like an older one
at a higher rate. A codec that is not listed counts like MP3."""

_LOW_RATE_BITS = 4
"""Bits of MP3 a sample of low-rate lossless sound is worth: 16 kHz mono counts as 64 kbit/s."""

_CODEC_NAMES: Mapping[str, str] = MappingProxyType(
    {"opus": "Opus", "vorbis": "Vorbis", "wavpack": "WavPack", "wmapro": "WMA Pro"}
    | {"wmav1": "WMA", "wmav2": "WMA", "wmalossless": "WMA Lossless"}
    | {"amr_nb": "AMR", "amr_wb": "AMR-WB"}
)


def codec_text(codec: str) -> str:
    """A sound codec as people know it: ``MP3``, ``Opus``, ``PCM``."""
    if codec.startswith("pcm_"):
        return "PCM"
    return _CODEC_NAMES.get(codec, codec.upper())


def _sound(candidate: Candidate) -> MediaMetadata | None:
    """The stored metadata of a sound file; None for other media and for files never read."""
    if candidate.record.media_type is not MediaType.AUDIO:
        return None
    return candidate.metadata


def _whole(meta: MediaMetadata, key: str) -> int | None:
    """A positive whole number of ``extra``."""
    value = meta.extra.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _is_lossless(meta: MediaMetadata) -> bool:
    return meta.extra.get("lossless") is True


def _low_rate(meta: MediaMetadata) -> bool:
    rate = _whole(meta, "sample_rate")
    return rate is not None and rate < FULL_RATE


class LosslessRule(_ValueRule):
    """A lossless file (FLAC, ALAC, WAV) before a lossy one, unless it was reduced to a
    telephone's sample rate (``FULL_RATE``).

    A lossless file *made from* a lossy one sounds no better than its source, and nothing in
    the metadata tells it from a real one: it is kept first here too. Seeing the difference
    takes a look at the sound itself.
    """

    name = "lossless"

    def value(self, candidate: Candidate) -> float | None:
        meta = _sound(candidate)
        if meta is None or "lossless" not in meta.extra:
            return None
        return float(_is_lossless(meta) and not _low_rate(meta))

    def reason(self, candidate: Candidate, value: float) -> str:
        meta = _sound(candidate)
        assert meta is not None
        return f"lossless ({codec_text(meta.codec or '')})" if value else ""


class SoundQualityRule(_ValueRule):
    """More of the sound kept: the bit rate, made comparable by ``MP3_EQUIVALENT``.

    The bit rate of a lossless file says how well it packs, not how good it is, so those
    compare by samples a second and channels. On a log scale rounded to a quarter of a
    doubling (about a fifth): less is not heard, and the table is no more exact than that.
    """

    name = "sound_quality"

    def value(self, candidate: Candidate) -> float | None:
        meta = _sound(candidate)
        if meta is None:
            return None
        bits = self._bits(meta)
        return None if bits is None else round(4 * math.log2(bits)) / 4

    @staticmethod
    def _bits(meta: MediaMetadata) -> float | None:
        """Bits a second an MP3 would need, roughly."""
        if _is_lossless(meta):
            rate = _whole(meta, "sample_rate")
            if rate is None:
                return None
            each = _LOW_RATE_BITS if _low_rate(meta) else 16
            return float(rate * (_whole(meta, "channels") or 1) * each)
        if meta.bitrate is None or meta.bitrate <= 0:
            return None
        return meta.bitrate * MP3_EQUIVALENT.get(meta.codec or "", 1.0)

    def reason(self, candidate: Candidate, value: float) -> str:
        meta = _sound(candidate)
        assert meta is not None
        rate = _whole(meta, "sample_rate")
        if _is_lossless(meta) and rate is not None:
            return f"more detail ({rate / 1000:g} kHz)"
        shown = bitrate_text(meta.bitrate or 0)
        return f"better sound quality ({codec_text(meta.codec or '')}, {shown})"


class SoundTagsRule(_ValueRule):
    """The copy that says what it is: artist, title, album and track in its tags, and a cover."""

    name = "sound_tags"

    def value(self, candidate: Candidate) -> float | None:
        meta = _sound(candidate)
        return None if meta is None else float(len(self._present(meta)))

    @staticmethod
    def _present(meta: MediaMetadata) -> list[str]:
        facts = {
            "artist": meta.artist,
            "title": meta.title,
            "album": meta.album,
            "track": meta.track,
            "cover": meta.extra.get("has_cover") is True,
        }
        return [name for name, present in facts.items() if present]

    def reason(self, candidate: Candidate, value: float) -> str:
        meta = _sound(candidate)
        assert meta is not None
        present = self._present(meta)
        return f"more complete tags ({', '.join(present)})" if present else ""


class VoiceNameRule(NameRule):
    """The name the recorder or messenger gave a voice note, before one somebody chose; a name
    that marks a copy comes last."""

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        found = super().score(candidate, group)
        if found.value >= 0 and looks_like_voice_note(candidate.record.rel_path, 0.0):
            return RuleScore(1.0, "name or format of a voice recorder")
        return found
