"""Keeper rules for sound files: the best copy of a recording, and the original voice note.

The rules read only the metadata the reader stored (``readers/audio.py``), so nothing has to be
decoded for them. What may be removed at all is decided in ``match.decisions``, not here.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from mediasift.core.types import MediaMetadata, MediaType, RuleScore
from mediasift.keeper.engine import Candidate, GroupRule, KeeperEngine
from mediasift.keeper.rules import NameRule, ReadOnlyRule
from mediasift.keeper.values import ValueRule, bitrate_text
from mediasift.match.voice import looks_like_voice_note


def sound_engine(avoid: GroupRule, common: Sequence[tuple[GroupRule, float]]) -> KeeperEngine:
    """Copies of one recording: lossless, then sound quality, then tags and a cover, each
    before everything after it (hard rules), and only then the rules every kind shares."""
    quality = [ReadOnlyRule(), LosslessRule(), SoundQualityRule(), SoundTagsRule()]
    return KeeperEngine([(avoid, 12.0), *common], hard=quality)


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


class LosslessRule(ValueRule):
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


class SoundQualityRule(ValueRule):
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


class SoundTagsRule(ValueRule):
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
