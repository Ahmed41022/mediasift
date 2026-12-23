"""Keeper rules for sound files: the best copy of a recording, and the original voice note.

**The numbers of a file can lie.** A FLAC made from a 96 kbit/s MP3 says "lossless", an MP3 at
320 kbit/s may have been made from the same one, a file at 22 kHz can have more bits a second
than a better one. So the members of a group are listened to (``hashing/sound_quality.py``,
:func:`ensure_sound_quality`), and a file loses its rank when **another member shows what it
lacks**: sound above the point where this one stops as if cut, or stereo where this one has one
channel. It then counts for what is left (:data:`SOUND_ENDS`), not for what its numbers say.

A cut on its own is never held against a file: music mastered with a low-pass filter, a radio
recording and an old one at a low rate have it too, and their copies have no more. That leaves
the case of a FLAC made from an MP3 beside only that MP3. Nothing in the sound says which of
the two was first, and they sound the same. **The lossless file is kept**: if it is a copy,
some space is lost, but if the MP3 is the copy, removing the FLAC would lose sound. The reason
then says where the sound ends.

Loudness counts for nothing here: a louder copy only seems better. What may be removed at all
is decided in ``match.decisions``, not here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from types import MappingProxyType

from mediasift.core import ffmpeg
from mediasift.core.types import FileRecord, MediaMetadata, MediaType, RuleScore
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.hashing.sound_quality import (
    FEATURE_SOUND,
    SOUND_VERSION,
    SoundProfile,
    lacks_top,
    listen,
)
from mediasift.hashing.store import FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext
from mediasift.keeper.engine import Candidate, GroupRule, KeeperEngine, Rule
from mediasift.keeper.rules import NameRule, ReadOnlyRule
from mediasift.keeper.values import ValueRule, bitrate_text, filled
from mediasift.match.tag_hints import normalise_title, tag_key
from mediasift.match.voice import looks_like_voice_note
from mediasift.readers.audio import suggest_tag_text

STAGE_SOUND_QUALITY = "sound quality"
_VERSIONS: Mapping[str, int] = MappingProxyType({FEATURE_SOUND: SOUND_VERSION})


def sound_engine(avoid: GroupRule, common: Sequence[tuple[GroupRule, float]]) -> KeeperEngine:
    """Copies of one recording: lossless, then sound quality, then tags and a cover, each
    before everything after it (hard rules), and only then the rules every kind shares."""
    quality = [ReadOnlyRule(), LosslessRule(), SoundQualityRule(), SoundTagsRule()]
    return KeeperEngine([(avoid, 12.0), *common], hard=quality)


# --------------------------------------------------------------------------- what the numbers say

FULL_RATE = 32_000
"""Samples a second from which a file can hold (nearly) all that people hear. A file below it
lacks the upper part of the sound, if there was any."""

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

_LOW_RATE_BITS = 2.5
"""Bits of MP3 a sample of low-rate lossless sound is worth: stereo at 22 kHz counts as 110
kbit/s. It ends where an MP3 at 64 does, but what is below is all there."""

SOUND_ENDS: Sequence[tuple[int, int]] = (
    (4_000, 24_000),
    (5_500, 32_000),
    (7_500, 48_000),
    (11_000, 64_000),
    (13_000, 80_000),
    (15_100, 96_000),
    (16_400, 128_000),
    (17_000, 160_000),
    (18_500, 192_000),
    (19_400, 256_000),
    (20_000, 320_000),
)
"""Where an MP3 (LAME) stops, in Hz, and its bit rate. Read the other way round it says what a
file that stops there is worth, whatever it is stored as. AAC and Vorbis measured the same once
their rates are made comparable by :data:`MP3_EQUIVALENT`."""

_USUAL_MARGIN = 1_800
"""Hz below the usual end for its bit rate at which a lossy file is taken for a copy of a
lesser one. Encoders differ in where they stop, and so do people's settings."""

_LOSSY_MONO = 64_000
_LOSSLESS_MONO = 80_000
"""The most a file with one channel is worth beside a stereo copy: less than a stereo MP3 at
96 kbit/s, more than one that is hardly fit to listen to."""

_NO_WITNESS = frozenset({"opus", "amr_nb", "amr_wb", "pcm_mulaw", "pcm_alaw", "pcm_u8", "pcm_s8"})
_WITNESS_BITS = 96_000
"""Files whose high sounds prove nothing. Opus fills wide bands (15.6 to 20 kHz is one) with
noise as loud as what was in them, so its copy of a low-passed file has "sound" up to 20 kHz;
so do other codecs at low rates. 8-bit sound has noise at every pitch."""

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


def _lossy_bits(meta: MediaMetadata) -> float | None:
    """The bit rate of a lossy file in bits of MP3."""
    if meta.bitrate is None or meta.bitrate <= 0:
        return None
    return meta.bitrate * MP3_EQUIVALENT.get(meta.codec or "", 1.0)


def _interpolated(value: float, table: Sequence[tuple[float, float]]) -> float:
    """The second column of a rising table for a ``value`` of the first."""
    if value <= table[0][0]:
        return table[0][1]
    for (low, a), (high, b) in pairwise(table):
        if value <= high:
            return a + (b - a) * (value - low) / (high - low)
    return table[-1][1]


def _worth_of_end(hertz: float) -> float:
    """Bits of MP3 that a file which stops at ``hertz`` is worth."""
    return _interpolated(hertz, SOUND_ENDS)


def _usual_end(bits: float) -> float:
    """Where a lossy file of so many bits of MP3 stops."""
    return _interpolated(bits, [(rate, hertz) for hertz, rate in SOUND_ENDS])


# --------------------------------------------------------------------------- listening


def _numbers_may_lie(metas: Collection[MediaMetadata]) -> bool:
    """Whether listening to the files of a group could change their order.

    Only a file that claims much can turn out to be worth less, and a mono copy only matters
    beside a stereo one. A group of plain low-rate copies is ranked by its numbers.
    """
    if len(metas) < 2:
        return False
    if len({min(2, _whole(meta, "channels") or 2) for meta in metas}) > 1:
        return True
    return any(_is_lossless(meta) or (_lossy_bits(meta) or 0) >= 150_000 for meta in metas)


def ensure_sound_quality(
    db: Database, job: JobContext, groups: Iterable[Collection[int]], *, workers: int = 0
) -> FeatureSummary:
    """Listen to the sound files of these groups (file ids) where it can matter.

    A few seconds of each file are decoded, once: the result is cached until the file changes.
    Files that lack it are only ranked by their metadata. Without ffmpeg nothing is done.
    """
    if not ffmpeg.available():
        return FeatureSummary()
    members = [frozenset(ids) for ids in groups]
    metas = MetadataRepo(db).get_many(frozenset[int]().union(*members))
    wanted = _wanted(members, metas)
    # Present files of enabled folders, without those that turned out to be unreadable.
    waiting = FeaturesRepo(db).iter_lacking(FEATURE_SOUND, SOUND_VERSION, [MediaType.AUDIO])
    lacking = [record for record in waiting if record.id in wanted] if wanted else []

    def compute(record: FileRecord) -> dict[str, bytes]:
        meta = metas[record.id]
        heard = listen(
            record.path,
            None if meta.duration_ms is None else meta.duration_ms / 1000,
            _whole(meta, "sample_rate"),
            cancelled=lambda: job.cancelled,
        )
        return {FEATURE_SOUND: heard.to_bytes()}

    with job.stage(STAGE_SOUND_QUALITY, len(lacking)) as stage:
        if not lacking:
            return FeatureSummary()
        return ensure_features(
            db,
            lacking,
            compute,
            _VERSIONS,
            job=job,
            stage=stage,
            workers=workers,
            hdd_workers=0,  # little is read of each file, and decoding it takes longer
        )


def _wanted(
    groups: Iterable[Collection[int]], metas: Mapping[int, MediaMetadata]
) -> frozenset[int]:
    """The files of the groups in which listening can matter."""
    return frozenset(
        file_id
        for ids in groups
        if _numbers_may_lie([metas[i] for i in ids if i in metas])
        for file_id in ids
        if file_id in metas
    )


# --------------------------------------------------------------------------- a file in its group


@dataclass(frozen=True, slots=True)
class _File:
    """What is known of one sound file: its metadata, and what was heard in it, if anything."""

    meta: MediaMetadata
    heard: SoundProfile | None

    @classmethod
    def of(cls, candidate: Candidate) -> _File | None:
        meta = _sound(candidate)
        if meta is None:
            return None
        return cls(meta, SoundProfile.from_bytes(candidate.features.get(FEATURE_SOUND)))

    @property
    def rate(self) -> int | None:
        return _whole(self.meta, "sample_rate")

    @property
    def end(self) -> float | None:
        """Hz at which the sound stops, heard or by the sample rate."""
        if self.heard is not None:
            return self.heard.wall
        return None if self.rate is None else self.rate / 2

    @property
    def is_witness(self) -> bool:
        """Whether sound that this file has and another lacks was surely in the original."""
        codec = self.meta.codec or ""
        if codec in _NO_WITNESS or codec.startswith("adpcm"):
            return False
        return _is_lossless(self.meta) or (_lossy_bits(self.meta) or 0) >= _WITNESS_BITS

    def lacks_top_of(self, other: _File) -> bool:
        """Whether ``other`` has high sounds that are missing here. Two files nobody listened
        to are judged by their sample rates; of one alone nothing can be said."""
        if self.heard is not None and other.heard is not None:
            return other.is_witness and lacks_top(self.heard, other.heard)
        if self.heard is not None or other.heard is not None:
            return False
        return (self.rate or FULL_RATE) < FULL_RATE <= (other.rate or 0)

    def lacks_stereo_of(self, other: _File) -> bool:
        if self.heard is not None and other.heard is not None:
            return self.heard.is_mono and other.heard.is_stereo
        if self.heard is not None or other.heard is not None:
            return False
        return _whole(self.meta, "channels") == 1 and (_whole(other.meta, "channels") or 1) > 1


@dataclass(frozen=True, slots=True)
class _Standing:
    """What a file is worth in its group.

    ``lossless``: it is, and no member shows that something is missing. ``bits``: its quality
    in bits of MP3 a second. ``shows_top``, ``shows_stereo``: it is a member that shows this of
    another, the former with the Hz where the other stops.
    """

    lossless: bool | None = None
    bits: float | None = None
    shows_top: float | None = None
    shows_stereo: bool = False


def _standings(group: Sequence[Candidate]) -> list[_Standing]:
    files = [_File.of(candidate) for candidate in group]
    known = [file for file in files if file is not None]
    return [_Standing() if file is None else _standing(file, known) for file in files]


def _standing(file: _File, group: Sequence[_File]) -> _Standing:
    cut = any(file.lacks_top_of(other) for other in group)
    mono = any(file.lacks_stereo_of(other) for other in group)
    # Only what was heard may be said: a sample rate is a promise.
    ends = [
        other.heard.wall
        for other in group
        if other.heard is not None and other.heard.wall is not None and other.lacks_top_of(file)
    ]
    lossless = None
    if "lossless" in file.meta.extra:
        lossless = _is_lossless(file.meta) and not cut and not mono
    return _Standing(
        lossless,
        _bits(file, cut, mono),
        min(ends) if ends else None,
        any(other.lacks_stereo_of(file) for other in group),
    )


def _bits(file: _File, cut: bool, mono: bool) -> float | None:
    """The quality of a file in bits of MP3 a second. ``cut``, ``mono``: what it lacks."""
    if not _is_lossless(file.meta):
        return _bits_of_lossy(file, cut, mono)
    if file.rate is None:
        return None
    bits = float(file.rate * (_whole(file.meta, "channels") or 1) * 16)
    if cut and file.end is not None:
        bits = _worth_of_end(file.end)
        if file.rate < 2 * file.end + 2_000:
            # Only its sample rate ends the sound: what is below is all there.
            bits = float(file.rate * (_whole(file.meta, "channels") or 1) * _LOW_RATE_BITS)
    return min(bits, _LOSSLESS_MONO) if mono else bits


def _bits_of_lossy(file: _File, cut: bool, mono: bool) -> float | None:
    bits = _lossy_bits(file.meta)
    if bits is None:
        return None
    if cut and file.end is not None and file.end < _usual_end(bits) - _USUAL_MARGIN:
        bits = min(bits, _worth_of_end(file.end))
    return min(bits, _LOSSY_MONO) if mono else bits


def _ends_early(file: _File) -> int | None:
    """Hz at which a file stops although its numbers promise more; None when it does not."""
    wall = file.heard.wall if file.heard is not None else None
    if wall is None or file.rate is None:
        return None
    promised = file.rate / 2
    if not _is_lossless(file.meta):
        promised = min(promised, _usual_end(_lossy_bits(file.meta) or 0))
    return wall if wall < min(promised, 20_000) - _USUAL_MARGIN else None


# --------------------------------------------------------------------------- rules


class _StandingRule(Rule):
    """A rule over :class:`_Standing`; what is unknown is neutral."""

    features = _VERSIONS

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        members = list(group) if candidate in group else [candidate, *group]
        return self.score_group(members)[members.index(candidate)]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        standings = _standings(group)
        raw = [self.value(standing) for standing in standings]
        scores = []
        for candidate, standing, known, value in zip(
            group, standings, raw, filled(raw), strict=True
        ):
            file = _File.of(candidate)
            reason = "" if known is None or file is None else self.reason(file, standing)
            scores.append(RuleScore(value, reason))
        return scores

    def value(self, standing: _Standing) -> float | None:
        raise NotImplementedError

    def reason(self, file: _File, standing: _Standing) -> str:
        raise NotImplementedError


class LosslessRule(_StandingRule):
    """A lossless file (FLAC, ALAC, WAV) before a lossy one, unless another member of the group
    shows that it lacks sound: then it was made from a lesser copy."""

    name = "lossless"

    def value(self, standing: _Standing) -> float | None:
        return None if standing.lossless is None else float(standing.lossless)

    def reason(self, file: _File, standing: _Standing) -> str:
        if not standing.lossless:
            return ""
        end = _ends_early(file)
        beside = "" if end is None else f", though its sound ends at {_kilohertz(end)}"
        return f"lossless ({codec_text(file.meta.codec or '')}){beside}"


class SoundQualityRule(_StandingRule):
    """More of the sound kept: the bit rate, made comparable by ``MP3_EQUIVALENT``, or less
    when another member has sound that this one lacks.

    The bit rate of a lossless file says how well it packs, not how good it is, so those
    compare by samples a second and channels. On a log scale rounded to a quarter of a
    doubling (about a fifth): less is not heard, and the table is no more exact than that.
    """

    name = "sound_quality"

    def value(self, standing: _Standing) -> float | None:
        return None if standing.bits is None else round(4 * math.log2(standing.bits)) / 4

    def reason(self, file: _File, standing: _Standing) -> str:
        more = []
        if standing.shows_top is not None:
            more.append(f"has sound above {_kilohertz(standing.shows_top)} that another file lacks")
        if standing.shows_stereo:
            more.append("stereo, unlike another file")
        shown = self._numbers(file, standing, bool(more))
        return ", ".join(([shown] if shown else []) + more)

    @staticmethod
    def _numbers(file: _File, standing: _Standing, more: bool) -> str:
        """The file's own numbers, and no praise that what was heard does not bear out."""
        early = _ends_early(file) is not None
        if _is_lossless(file.meta):
            detail = f"{(file.rate or 0) / 1000:g} kHz"
            if not standing.lossless:
                return f"better sound quality ({codec_text(file.meta.codec or '')}, {detail})"
            return "" if early or more else f"more detail ({detail})"
        shown = f"{codec_text(file.meta.codec or '')}, {bitrate_text(file.meta.bitrate or 0)}"
        return f"better sound quality{' on paper' if early else ''} ({shown})"


def _kilohertz(hertz: float) -> str:
    return f"{hertz / 1000:.0f} kHz"


# --------------------------------------------------------------------------- tags

_NO_ALBUM = frozenset(
    normalise_title(text)
    for text in (
        "unknown", "unknown album", "album", "no album", "none", "n/a", "untitled album",
        "ألبوم", "البوم غير معروف", "ألبوم غير معروف", "غير معروف", "بدون ألبوم", "مجهول",
    )
)  # fmt: skip
_DAMAGED_TAG = 0.1
"""What a tag in the wrong character set is worth: less than any that can be read, but more
than none, as "Fix tags" can often repair it."""


def _says_something(name: str, text: str) -> bool:
    """False for the words programs write when they know nothing, and for "????".

    ``match.tag_hints`` knows them for artists and titles, but judges both together: the other
    half is given as a name that is surely one.
    """
    if name == "artist":
        return tag_key(MediaMetadata(artist=text, title="Yesterday")) is not None
    if name == "title":
        return tag_key(MediaMetadata(artist="Fairuz", title=text)) is not None
    if name == "track":
        return re.search(r"[1-9]", text) is not None
    found = normalise_title(text)
    return bool(found) and found not in _NO_ALBUM


class SoundTagsRule(ValueRule):
    """The copy that says what it is: artist, title, album and track in its tags, and a cover.

    Only text that says something counts: not "Unknown artist" or "Track 01", and next to
    nothing for Arabic that was read in the wrong character set.
    """

    name = "sound_tags"

    def value(self, candidate: Candidate) -> float | None:
        meta = _sound(candidate)
        if meta is None:
            return None
        good, damaged = self._present(meta)
        return len(good) + _DAMAGED_TAG * damaged

    @staticmethod
    def _present(meta: MediaMetadata) -> tuple[list[str], int]:
        """The names of the usable tags, and how many are there but damaged."""
        texts = {
            "artist": meta.artist,
            "title": meta.title,
            "album": meta.album,
            "track": meta.track,
        }
        good, damaged = [], 0
        for name, text in texts.items():
            if not text:
                continue
            if suggest_tag_text(text) is not None:
                damaged += 1
            elif _says_something(name, text):
                good.append(name)
        if meta.extra.get("has_cover") is True:
            good.append("cover")
        return good, damaged

    def reason(self, candidate: Candidate, value: float) -> str:
        meta = _sound(candidate)
        assert meta is not None
        good, damaged = self._present(meta)
        if good:
            return f"more complete tags ({', '.join(good)})"
        return "has tags, though their text is damaged" if damaged else ""


# --------------------------------------------------------------------------- voice notes

_MESSENGER_NAME = re.compile(
    r"^(?:copy of )?(?:ptt-\d|whatsapp ptt|(?:audio_|signal-)\d{4}-\d\d-\d\d)",
    re.IGNORECASE,
)
_CONVERTED_TO = frozenset({".mp3", ".wav", ".flac", ".wma", ".aif", ".aiff"})
"""Formats no messenger records in: a note with a messenger's name in one was converted."""


class VoiceNameRule(NameRule):
    """The name the recorder or messenger gave a voice note, before one somebody chose; a name
    that marks a copy comes last. A messenger's name in a format it does not record in stays
    behind the original, but before any other name."""

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        found = super().score(candidate, group)
        path = candidate.record.rel_path
        if found.value < 0:
            return found
        if _MESSENGER_NAME.match(path.stem) and path.suffix.lower() in _CONVERTED_TO:
            return RuleScore(0.5, "name of a voice note, converted")
        if looks_like_voice_note(path, 0.0):
            return RuleScore(1.0, "name or format of a voice recorder")
        # NameRule knows the names of cameras; many recorders use the same date and time.
        return RuleScore(found.value, "name of a recorder") if found.value > 0 else found
