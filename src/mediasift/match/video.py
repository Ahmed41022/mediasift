"""Whole-video duplicates: the same recording re-encoded, scaled, re-muxed, at another frame rate.

A part of a longer video is the clip finder's job (``match/clips.py``); here both files show
the same thing from start to end. The pipeline:

1. Video signatures (``hashing/video.py``: a pHash and dHash every half second) and sound
   fingerprints (``hashing/audio_fp.py``) are computed where they are lacking, so a second
   run only decodes new files.
2. Videos that are mostly low detail (black, flat: more than ``MOSTLY_LOW_DETAIL`` of their
   samples) are left out: their few usable samples say too little either way.
3. **Picture candidates** come from a :class:`HashIndex` over the pHash of every usable sample
   of every video. ``PROBES`` well-spread samples of each video are looked up within the
   threshold, and the videos they hit whose durations agree (:func:`durations_agree`) are
   candidates. Sorting by duration and comparing every pair inside the duration window was
   the other way offered; it was not chosen for the picture because phone libraries hold many
   videos of nearly the same length (15 s and 30 s stories, short clips), and the window then
   holds hundreds of videos while the index only returns those sharing a picture. Every
   sample is in the index, so a copy is found from either side as soon as one probe lands on
   a usable moment of it. Memory grows with the samples and the candidate pairs, never with
   the square of the number of videos.
4. **Confirming by picture** (:func:`picture_match`): the samples are lined up by time at
   offset 0 and one sample either way (container start times differ), and the pair matches
   when at least ``AGREE_SHARE`` of the compared samples are within the threshold on both
   pHash and dHash. Measured on generated copies in 6.2 (re-encoded at crf 32, half size,
   mkv, mov, 15 against 30 fps, irregular frame rate, black intro, rotation baked against
   metadata): at most 4 bits (5 with Linux's ffmpeg 6.1), median 0. Unrelated videos: at
   least 21 bits on dHash (once 18) and 24 on pHash, median about 32. The default of 10 bits
   is twice the worst copy and 8 under the closest unrelated sample; requiring 80% of the
   samples to agree on both hashes leaves room for a few odd frames in a copy (a different
   last frame, a dropped scene change) while an unrelated video would need most of its
   moments to look alike.
5. **Confirming by sound**: videos whose durations are within ``SOUND_DURATION`` (1 s) are
   taken in order of duration and their sound compared (:func:`audio_fp.compare` within
   ``SOUND_MAX_OFFSET``). The fingerprints of the videos inside the window are the only ones
   held in memory. A pair the picture does not confirm but whose sound is the same over the
   whole length (:func:`audio_fp.same_sound`) is confirmed **by sound only**: the member's
   evidence says ``"by": "sound"`` and the group's confidence is lowered to at most
   ``SOUND_ONLY_CONFIDENCE``. Two different videos with the same soundtrack (one song under
   two scenes) are the known risk of this, so such members must never be removed
   automatically; suggestions leave them undecided. When the picture confirms a pair whose
   sound was compared too, the sound's agreement is recorded as evidence.

   The sound pass looks at every pair of videos with sound inside the 1-second window: an
   index like the picture's does not exist for sound under another picture. Whole blocks of
   sounds are compared at once (:func:`sharing_sounds`), which rules out a pair only when no
   offset could pass; the few pairs left are checked by :func:`may_share_sound` and compared
   by :func:`audio_fp.compare`. A library with many videos of one length still pays for every
   pair in the window, but only some microseconds each: 1.9 million pairs among 8,000 videos
   took half a minute.
6. Pairs of identical files (equal full hashes, as the exact matcher stores them) are left
   out unless ``include_exact``, as for pictures.
7. Groups are stars (:func:`match.similar.star_groups`), centre first. A member must not
   contradict any member already in: two members are compatible when they are confirmed
   against each other (by picture or by sound), are identical files, or their sound cannot
   be compared (one is silent, or the lengths differ by more than ``SOUND_DURATION``) while
   one of them has no pair confirmed by picture at all, so its picture is not expected to
   agree with anything. So a silent copy and a mirrored copy with the original's sound can
   share the original's group, but two picture copies that do not look alike never do.
   Without that last case a sound-only copy would be shut out by every silent copy.

Each member's ``distance`` is the share of compared samples whose picture disagrees with the
centre (1.0 when none could be compared), so sound-only members come last.
"""

from __future__ import annotations

import logging
import math
import os
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import MatchGroup, MatchKind, MatchMember
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.hashing.audio_fp import (
    BITS,
    HOP_SECONDS,
    MIN_COMPARED_SECONDS,
    SAME_BER,
    AudioFingerprintSummary,
    AudioMatch,
    Fingerprint,
    compare,
    ensure_audio_fingerprints,
    load_fingerprints,
    same_sound,
)
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.hashing.video import (
    MISSING,
    VideoFeatureSummary,
    VideoSignature,
    aligned_distances,
    ensure_video_features,
    frame_index,
    load_video_signatures,
)
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.match.index import HashIndex
from mediasift.match.similar import Star, star_groups

log = logging.getLogger(__name__)

STAGE_PICTURES = "comparing videos"
STAGE_SOUND = "comparing sound"
STAGE_GROUPS = "grouping videos"

PRESETS: Mapping[str, int] = {"strict": 6, "normal": 10, "loose": 14}
"""Bits per sample, on pHash and on dHash. Copies measured at most 5, unrelated videos at
least 18; even ``loose`` keeps 4 bits under that."""
MAX_THRESHOLD = 32

AGREE_SHARE = 0.8
"""Share of the compared samples that must agree for the picture to confirm a pair."""
MIN_SAMPLES = 2
"""Fewest samples compared (a second of video) for the picture to say anything."""
MIN_COVERAGE = 0.5
"""Share of a video's usable samples that must find a usable partner in the other video."""
MOSTLY_LOW_DETAIL = 0.5
"""Videos with a larger share of low-detail samples than this are left out."""

DURATION_SECONDS = 1.0
DURATION_SHARE = 0.02
"""Durations agree within ``max(DURATION_SECONDS, DURATION_SHARE * longer)``: a re-mux or a
re-encode may gain or lose a frame or a container's padding, not a fiftieth of the length."""
PROBES = 5
"""Samples of each video looked up in the frame index for candidates."""

SOUND_DURATION = 1.0
"""Sound confirms a pair only when the durations are within this many seconds."""
SOUND_MAX_OFFSET = 1.0
"""Seconds the sound of one copy may be shifted against the other's."""
SOUND_ONLY_CONFIDENCE = 0.5
"""Highest confidence of a group with a member confirmed by sound alone. Groups confirmed by
picture are at ``AGREE_SHARE`` or more, so sound-only groups always rank below them."""


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Cut-offs derived from one threshold in bits (0 to 32)."""

    bits: int
    share: float = AGREE_SHARE

    @classmethod
    def of(cls, threshold: int | str) -> Thresholds:
        """From a number of bits or a preset name."""
        if isinstance(threshold, str):
            if threshold not in PRESETS:
                raise ValueError(f"unknown preset {threshold!r}: use one of {', '.join(PRESETS)}")
            threshold = PRESETS[threshold]
        if not 0 <= threshold <= MAX_THRESHOLD:
            raise ValueError(f"the threshold is between 0 and {MAX_THRESHOLD}, not {threshold}")
        return cls(bits=threshold)


def durations_agree(a: float, b: float) -> bool:
    """True when two lengths in seconds can be those of copies of one video."""
    return abs(a - b) <= max(DURATION_SECONDS, DURATION_SHARE * max(a, b))


# --------------------------------------------------------------------------- picture


@dataclass(frozen=True, slots=True)
class PictureMatch:
    """How the samples of ``b`` line up with those of ``a`` at the offset that fits best.

    ``offset``: seconds to add to a time in ``a`` to find the same moment in ``b``.
    ``share``: of the ``samples`` compared (usable in both), the share within the threshold
    on both pHash and dHash. ``phash`` and ``dhash``: median bits of the compared samples.
    """

    offset: float
    share: float
    samples: int
    phash: float
    dhash: float


def picture_match(a: VideoSignature, b: VideoSignature, bits: int) -> PictureMatch | None:
    """The best of offsets 0 and one sample either way, by share of agreeing samples.

    None when no offset compares at least ``MIN_SAMPLES`` samples and ``MIN_COVERAGE`` of
    the usable samples of the video compared from. Samples are taken from the video sampled
    less often (a recording past an hour), so each finds a partner in the other.
    """
    flip = a.interval < b.interval
    first, second = (b, a) if flip else (a, b)
    needed = max(MIN_SAMPLES, math.ceil(MIN_COVERAGE * int(first.usable.sum())))
    best: PictureMatch | None = None
    for offset in (0.0, -second.interval, second.interval):
        distances = aligned_distances(first, second, offset)
        found = distances[0] != MISSING
        compared = int(found.sum())
        if compared < needed:
            continue
        agree = found & (distances[0] <= bits) & (distances[1] <= bits)
        share = int(agree.sum()) / compared
        if best is None or share > best.share:
            best = PictureMatch(
                offset=offset,
                share=share,
                samples=compared,
                phash=float(np.median(distances[0, found])),
                dhash=float(np.median(distances[1, found])),
            )
    if best is not None and flip:
        best = PictureMatch(-best.offset, best.share, best.samples, best.phash, best.dhash)
    return best


# --------------------------------------------------------------------------- sound

_SHIFT_WORK = 1 << 20
"""Sub-fingerprints compared at once by :func:`may_share_sound`: a few MB of working arrays."""


def may_share_sound(a: Fingerprint, b: Fingerprint) -> bool:
    """False only when :func:`audio_fp.same_sound` of the pair within ``SOUND_MAX_OFFSET``
    cannot hold: no shift leaves ``MIN_COMPARED_SECONDS`` of sound in both that differ in at
    most ``SAME_BER`` of their bits.

    The same bits as :func:`audio_fp.compare` counts, for every shift at once in a few NumPy
    calls instead of one at a time: most pairs in the duration window are unrelated, and
    this keeps the sound pass about ten times faster. A pair it lets through is compared.
    """
    reach = math.ceil(SOUND_MAX_OFFSET / HOP_SECONDS - 1e-9)
    count = len(a)
    if count == 0 or len(b) == 0:
        return False
    # b padded with silence so that window k lines a[i] up with b[i + k - reach].
    tail = max(reach, count + reach - len(b))
    values = np.concatenate([np.zeros(reach, np.uint32), b.values, np.zeros(tail, np.uint32)])
    silent = np.concatenate([np.ones(reach, np.bool_), b.silent, np.ones(tail, np.bool_)])
    windows = np.lib.stride_tricks.sliding_window_view(values, count)
    quiet = np.lib.stride_tricks.sliding_window_view(silent, count)
    needed = math.ceil(MIN_COMPARED_SECONDS / HOP_SECONDS)
    step = max(1, _SHIFT_WORK // count)
    for start in range(0, 2 * reach + 1, step):
        stop = min(start + step, 2 * reach + 1)
        usable = ~(quiet[start:stop] | a.silent)
        errors = np.bitwise_count(windows[start:stop] ^ a.values)
        compared = usable.sum(axis=1)
        wrong = np.where(usable, errors, 0).sum(axis=1, dtype=np.int64)
        if bool(np.any((compared >= needed) & (wrong <= SAME_BER * BITS * compared))):
            return True
    return False


_ROWS, _COLUMNS = 16, 64
_WAVES = 200
"""Sounds compared, and frequencies added up, in one product of matrices. From about twice
as many on, the library that multiplies shares the work out over all processors. For numbers this
small, starting and waiting for them takes ten times longer than the work."""
_Spectrum = NDArray[np.complex64]
_BLOCK_BYTES = 32 << 20
"""Memory of the spectra of the sounds of one block, and of the products of two."""


def sharing_sounds(
    sounds: Sequence[Fingerprint],
    firsts: int,
    stops: Sequence[int],
    threads: int = 1,
    cancel: CancelToken | None = None,
) -> list[tuple[int, int]]:
    """The pairs ``(a, b)`` with ``a < firsts`` and ``a < b < stops[a]`` whose sounds may be the
    same: at least all for which :func:`may_share_sound` holds, and hardly any other. ``stops``
    must not fall.

    There are millions of such pairs in a library with some thousand videos of one length
    (stories, the movies of Live Photos). With every bit written as 1 or -1, and as 0 where it is
    silent, the sum of the products of two sounds is the number of bits that agree less those
    that differ. The Fourier transform gives this sum for all shifts at once, from one product
    for each frequency, and products of matrices do that for whole blocks of sounds: a few
    microseconds a pair. The rounding is far below the one bit that is allowed for it here.

    ``cancel`` is asked before every product of two blocks, in every thread, as all of them
    together may take a quarter of a minute. The blocks still waiting then end at once.
    """
    asked = cancel if cancel is not None else CancelToken()
    reach = math.ceil(SOUND_MAX_OFFSET / HOP_SECONDS - 1e-9)
    needed = math.ceil(MIN_COMPARED_SECONDS / HOP_SECONDS)
    # One sound may be far longer than its video: it must not make the others wait.
    usual = _usual_length(sounds[:firsts])
    found = [
        (a, b) for a in range(firsts) if len(sounds[a]) > usual for b in range(a + 1, stops[a])
    ]
    longest = max(len(sound) for sound in sounds[:firsts] if len(sound) <= usual)
    size = longest + 2 * reach
    size += -size % 16
    back = _shifts_back(size, reach)
    wide = max(1, min(_COLUMNS, _BLOCK_BYTES // (size // 2 * (BITS + 1) * 8)))
    high = max(1, min(_ROWS, _BLOCK_BYTES // (size // 2 * wide * 8)))
    mine: list[tuple[int, _Spectrum, _Spectrum]] = []
    for at in range(0, firsts, high):
        asked.raise_if_cancelled()
        block = _spectra(sounds[at : min(at + high, firsts)], size, longest)
        signs, heard = (np.ascontiguousarray(part.transpose(0, 2, 1).conj()) for part in block)
        mine.append((at, signs, heard))

    def compare_with(start: int) -> list[tuple[int, int]]:
        """The pairs of all of the first sounds with the block of others at ``start``."""
        asked.raise_if_cancelled()
        pairs: list[tuple[int, int]] = []
        their_signs, their_heard = _spectra(sounds[start : start + wide], size, longest + reach)
        end = start + their_signs.shape[2]
        for first, signs, heard in mine:
            last = first + signs.shape[1]
            if first >= end - 1 or stops[last - 1] <= start:
                continue
            asked.raise_if_cancelled()
            agreeing = _at_shifts(signs @ their_signs, back)
            compared = _at_shifts(heard * their_heard, back)
            wrong = (compared * BITS - agreeing) / 2
            near = (compared >= needed - 0.5) & (wrong <= (SAME_BER * BITS + 1e-3) * compared + 1)
            rows, columns = np.nonzero(near.any(axis=0).reshape(last - first, end - start))
            pairs += [
                (a, b)
                for a, b in zip((rows + first).tolist(), (columns + start).tolist(), strict=True)
                if a < b < stops[a] and len(sounds[a]) <= usual
            ]
        return pairs

    with ThreadPoolExecutor(threads) as pool:
        for pairs in pool.map(compare_with, range(0, len(sounds), wide)):
            found += pairs
    return sorted(found)


def _usual_length(sounds: Sequence[Fingerprint]) -> int:
    """The length of most of these sounds and somewhat more, in sub-fingerprints."""
    middle = sorted(len(sound) for sound in sounds)[len(sounds) // 2]
    return middle + middle // 4 + 2 * math.ceil(SOUND_DURATION / HOP_SECONDS)


def _spectra(sounds: Sequence[Fingerprint], size: int, longest: int) -> tuple[_Spectrum, _Spectrum]:
    """The spectra (frequency, bit, sound) of the first ``longest`` sub-fingerprints of each
    sound as signs, and (frequency, 1, sound) of where it is heard."""
    values = np.zeros((len(sounds), size), dtype=">u4")
    heard = np.zeros((len(sounds), 1, size), dtype=np.float32)
    for row, sound in enumerate(sounds):
        count = min(len(sound), longest)
        values[row, :count] = sound.values[:count]
        heard[row, 0, :count] = ~sound.silent[:count]
    bits = np.unpackbits(values.view(np.uint8).reshape(len(sounds), size, BITS // 8), axis=2)
    signs = bits.transpose(0, 2, 1).astype(np.float32)
    signs *= 2
    signs -= 1
    signs *= heard
    spectra = (np.fft.rfft(part, axis=2).transpose(2, 1, 0) for part in (signs, heard))
    first, second = (np.ascontiguousarray(part, dtype=np.complex64) for part in spectra)
    return first, second


def _shifts_back(size: int, reach: int) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """What turns a spectrum into the values at the shifts up to ``reach`` either way, for its
    real and its imaginary part."""
    waves = np.arange(size // 2 + 1)
    weight = np.where((waves == 0) | (waves == size // 2), 1.0, 2.0) / size
    angles = 2 * np.pi * np.outer(np.arange(-reach, reach + 1), waves) / size
    return (np.cos(angles) * weight).astype(np.float32), (np.sin(angles) * weight).astype(
        np.float32
    )


def _at_shifts(
    product: _Spectrum, back: tuple[NDArray[np.float32], NDArray[np.float32]]
) -> NDArray[np.float32]:
    """The sums (shift, pair) of the products (frequency, one sound, the other)."""
    flat = product.reshape(len(product), -1).T
    sums = np.zeros((len(flat), len(back[0])), dtype=np.float32)
    for part, turn in ((flat.real, back[0]), (-flat.imag, back[1])):
        columns = np.ascontiguousarray(part)[:, :, None]
        for start in range(0, len(product), _WAVES):
            waves = slice(start, start + _WAVES)
            sums += np.matmul(turn[None, :, waves], columns[:, waves])[:, :, 0]
    return sums.T


# --------------------------------------------------------------------------- pairs


@dataclass(slots=True)
class _Edge:
    """A confirmed pair, its matches seen from the smaller row to the larger."""

    by: str  # "picture" or "sound"
    picture: PictureMatch | None
    sound: AudioMatch | None = None

    @property
    def distance(self) -> float:
        """Share of the compared samples whose picture disagrees; 1.0 when none compared."""
        return 1.0 - self.picture.share if self.picture is not None else 1.0

    @property
    def confidence(self) -> float:
        """The share of agreeing samples; by sound alone, ``SOUND_ONLY_CONFIDENCE`` scaled by
        the share of agreeing sound bits, so never above it."""
        if self.by == "picture":
            return 1.0 - self.distance
        ber = self.sound.ber if self.sound is not None else 1.0
        return SOUND_ONLY_CONFIDENCE * (1.0 - ber)

    def evidence(self, sign: float) -> dict[str, Any]:
        """The numbers that decided, with offsets from the centre (``sign`` -1 to turn them)."""
        found: dict[str, Any] = {"by": self.by}
        if self.picture is not None:
            found |= {
                "agree": round(self.picture.share, 3),
                "samples": self.picture.samples,
                "offset": round(sign * self.picture.offset + 0.0, 3),
                "phash": self.picture.phash,
                "dhash": self.picture.dhash,
            }
        if self.sound is not None:
            found |= {
                "same_sound": same_sound(self.sound),
                "sound_ber": round(self.sound.ber, 3),
                "sound_offset": round(sign * self.sound.offset + 0.0, 3),
                "sound_coverage": round(min(self.sound.coverage_a, self.sound.coverage_b), 3),
            }
        return found


@dataclass(slots=True)
class _Pairs:
    """Confirmed pairs by (smaller row, larger row), and the counts of the work done.
    ``partners``: the rows that the picture has confirmed for each row."""

    edges: dict[tuple[int, int], _Edge] = field(default_factory=dict)
    partners: dict[int, list[int]] = field(default_factory=dict)
    copies: set[tuple[int, int]] = field(default_factory=set)
    with_sound: set[int] = field(default_factory=set)
    candidates: int = 0
    sound_compared: int = 0

    def graph(self) -> dict[int, dict[int, float]]:
        graph: dict[int, dict[int, float]] = {}
        for (a, b), edge in self.edges.items():
            graph.setdefault(a, {})[b] = edge.distance
            graph.setdefault(b, {})[a] = edge.distance
        return graph


def _key(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


_SOUND_THREADS = max(1, min(4, os.cpu_count() or 1))
"""Threads that compare sounds. Each needs some tens of MB for long ones."""
_SOUND_ROWS = 256
_SOUND_SECONDS = 10_000
"""Videos whose sounds are compared together with all others within reach: so many at most, and
of so many seconds in all (some 50 MB of spectra)."""


class _SoundWindow:
    """Fingerprints of the videos in a sliding window of durations, loaded a batch at a time.

    Positions are in order of duration; :meth:`forget_before` drops what fell out of the
    window, so memory follows the window, not the library.
    """

    BATCH = 256

    def __init__(self, db: Database, ids: Sequence[int]) -> None:
        self._db = db
        self._ids = ids
        self._loaded = 0
        self._cache: dict[int, Fingerprint | None] = {}

    def get(self, position: int) -> Fingerprint | None:
        """The fingerprint at ``position`` when it has sound, else None."""
        while position >= self._loaded:
            stop = min(len(self._ids), self._loaded + self.BATCH)
            found = load_fingerprints(self._db, self._ids[self._loaded : stop])
            for at in range(self._loaded, stop):
                fingerprint = found.get(self._ids[at])
                self._cache[at] = fingerprint if fingerprint and fingerprint.has_sound else None
            self._loaded = stop
        return self._cache[position]

    def forget_before(self, position: int) -> None:
        for at in [at for at in self._cache if at < position]:
            del self._cache[at]


# --------------------------------------------------------------------------- matcher


@dataclass(frozen=True, slots=True)
class SimilarVideoResult:
    """Counts of a finished run. The groups themselves are in the library.

    ``videos``: signatures loaded; ``low_detail``: of those, left out as mostly low detail.
    ``candidates``: pairs compared by picture; ``sound_compared``: pairs compared by sound.
    ``confirmed``: pairs kept (exact copies left out), ``by_sound`` of them by sound alone.
    """

    run: MatchRun
    groups: int
    reclaimable_bytes: int
    videos: int
    low_detail: int
    candidates: int
    sound_compared: int
    confirmed: int
    by_sound: int
    signatures: VideoFeatureSummary = field(default_factory=VideoFeatureSummary)
    fingerprints: AudioFingerprintSummary = field(default_factory=AudioFingerprintSummary)


class SimilarVideoMatcher:
    """Groups copies of one whole video among the present videos of enabled roots."""

    name = "similar_video"
    version = 1

    def __init__(
        self,
        db: Database,
        *,
        threshold: int | str = PRESETS["normal"],
        include_exact: bool = False,
        workers: int = 0,
    ) -> None:
        self._db = db
        self.thresholds = Thresholds.of(threshold)
        self._include_exact = include_exact
        self._workers = workers

    def run(self, job: JobContext) -> SimilarVideoResult:
        """Compute lacking features, compare, and replace the stored similar-video groups.

        A cancelled run leaves the previous groups as they were and keeps the features.
        """
        signatures = ensure_video_features(self._db, job, workers=self._workers)
        fingerprints = ensure_audio_fingerprints(self._db, job, workers=self._workers)
        loaded = load_video_signatures(self._db, job)
        videos = [s for s in loaded if s.low_detail_share <= MOSTLY_LOW_DETAIL]
        pairs = _Pairs()
        self._picture_pairs(videos, pairs, job)
        self._sound_pairs(videos, pairs, job)
        if not self._include_exact:
            self._drop_copies(videos, pairs)
        with job.stage(STAGE_GROUPS) as stage:
            groups = self._groups(videos, pairs, job)
            stage.advance(len(groups))
            job.raise_if_cancelled()
            run = MatchesRepo(self._db).replace_run(
                MatchKind.SIMILAR_VIDEO,
                _checked(groups, job),
                matcher=self.name,
                matcher_version=self.version,
                params={"threshold": self.thresholds.bits, "include_exact": self._include_exact},
            )
        result = SimilarVideoResult(
            run=run,
            groups=len(groups),
            reclaimable_bytes=sum(group.reclaimable_bytes for group in groups),
            videos=len(loaded),
            low_detail=len(loaded) - len(videos),
            candidates=pairs.candidates,
            sound_compared=pairs.sound_compared,
            confirmed=len(pairs.edges),
            by_sound=sum(1 for edge in pairs.edges.values() if edge.by == "sound"),
            signatures=signatures,
            fingerprints=fingerprints,
        )
        log.info(
            "similar videos: %d groups from %d confirmed pairs (%d by sound only) of %d"
            " compared by picture and %d by sound, among %d videos (%d mostly low detail,"
            " left out); threshold %d",
            result.groups,
            result.confirmed,
            result.by_sound,
            result.candidates,
            result.sound_compared,
            result.videos,
            result.low_detail,
            self.thresholds.bits,
        )
        return result

    # --- pairs ---

    def _picture_pairs(
        self, videos: Sequence[VideoSignature], pairs: _Pairs, job: JobContext
    ) -> None:
        bits = self.thresholds.bits
        with job.stage(STAGE_PICTURES, len(videos)) as stage:
            for a, b in _picture_candidates(videos, bits, job):
                pairs.candidates += 1
                found = picture_match(videos[a], videos[b], bits)
                if found is not None and found.share >= self.thresholds.share:
                    pairs.edges[(a, b)] = _Edge("picture", found)
                    pairs.partners.setdefault(a, []).append(b)
                    pairs.partners.setdefault(b, []).append(a)
            stage.advance(len(videos))

    def _sound_pairs(
        self, videos: Sequence[VideoSignature], pairs: _Pairs, job: JobContext
    ) -> None:
        """Compare the sound of every pair within ``SOUND_DURATION``, in order of duration."""
        order = sorted(range(len(videos)), key=lambda row: videos[row].duration)
        durations = [videos[row].duration for row in order]
        window = _SoundWindow(self._db, [videos[row].file_id for row in order])
        with job.stage(STAGE_SOUND, len(order)) as stage:
            start = 0
            while start < len(order):
                job.raise_if_cancelled()
                window.forget_before(start)
                stop = self._sound_run(videos, pairs, order, durations, window, start, job)
                stage.advance(stop - start)
                start = stop

    def _sound_run(
        self,
        videos: Sequence[VideoSignature],
        pairs: _Pairs,
        order: Sequence[int],
        durations: Sequence[float],
        window: _SoundWindow,
        start: int,
        job: JobContext,
    ) -> int:
        """Compare some videos from position ``start`` on, of about one length, with all later
        ones within reach. Returns the position after them."""
        some = max(1, min(_SOUND_ROWS, int(_SOUND_SECONDS / max(1.0, durations[start]))))
        stop = start + 1
        while stop < min(start + some, len(order)) and (
            durations[stop] - durations[start] <= SOUND_DURATION
        ):
            stop += 1
        end = stop
        while end < len(order) and durations[end] - durations[stop - 1] <= SOUND_DURATION:
            end += 1
        ats = [at for at in range(start, end) if window.get(at) is not None]
        sounds = [sound for at in ats if (sound := window.get(at)) is not None]
        firsts = bisect_left(ats, stop)
        if not firsts:
            return stop
        stops, last = [], 0
        for row in range(firsts):
            while last < len(ats) and durations[ats[last]] - durations[ats[row]] <= SOUND_DURATION:
                last += 1
            stops.append(last)
            pairs.with_sound.add(order[ats[row]])
            pairs.sound_compared += last - row - 1
        place = {order[at]: row for row, at in enumerate(ats)}
        threads = min(self._workers or _SOUND_THREADS, _SOUND_THREADS)
        wanted = set(sharing_sounds(sounds, firsts, stops, threads, job.cancel))
        wanted.update(self._confirmed_among(pairs, place, stops))
        for a, b in sorted(wanted):
            job.raise_if_cancelled()
            self._compare_sound(
                videos, pairs, (order[ats[a]], order[ats[b]]), (sounds[a], sounds[b])
            )
        return stop

    @staticmethod
    def _confirmed_among(
        pairs: _Pairs, place: Mapping[int, int], stops: Sequence[int]
    ) -> Iterator[tuple[int, int]]:
        """The pairs that the picture has confirmed, by their places in a run: their sound is
        noted too, whatever it says."""
        for row, first in place.items():
            if first >= len(stops):
                continue
            for other in pairs.partners.get(row, ()):
                second = place.get(other)
                if second is not None and first < second < stops[first]:
                    yield first, second

    def _compare_sound(
        self,
        videos: Sequence[VideoSignature],
        pairs: _Pairs,
        rows: tuple[int, int],
        sounds: tuple[Fingerprint, Fingerprint],
    ) -> None:
        if rows[0] > rows[1]:
            rows, sounds = (rows[1], rows[0]), (sounds[1], sounds[0])
        edge = pairs.edges.get(rows)
        if edge is None and not may_share_sound(*sounds):
            return
        found = compare(*sounds, max_offset=SOUND_MAX_OFFSET)
        if edge is not None:
            edge.sound = found
        elif found is not None and same_sound(found):
            picture = picture_match(videos[rows[0]], videos[rows[1]], self.thresholds.bits)
            pairs.edges[rows] = _Edge("sound", picture, found)

    def _drop_copies(self, videos: Sequence[VideoSignature], pairs: _Pairs) -> None:
        """Forget pairs of identical files: those are exact duplicates."""
        rows = {row for pair in pairs.edges for row in pair}
        by_id = FeaturesRepo(self._db).get_many(
            (videos[row].file_id for row in rows), FEATURE_FULL, FULL_VERSION
        )
        full = {row: by_id.get(videos[row].file_id) for row in rows}
        for a, b in list(pairs.edges):
            if full[a] is not None and full[a] == full[b]:
                del pairs.edges[(a, b)]
                pairs.copies.add((a, b))

    # --- groups ---

    def _groups(
        self, videos: Sequence[VideoSignature], pairs: _Pairs, job: JobContext
    ) -> list[MatchGroup]:
        by_picture = {
            row for pair, edge in pairs.edges.items() if edge.by == "picture" for row in pair
        }

        def sound_comparable(a: int, b: int) -> bool:
            close = abs(videos[a].duration - videos[b].duration) <= SOUND_DURATION
            return close and a in pairs.with_sound and b in pairs.with_sound

        def compatible(a: int, b: int) -> bool:
            key = _key(a, b)
            if key in pairs.edges or key in pairs.copies:
                return True
            return not sound_comparable(a, b) and not (a in by_picture and b in by_picture)

        found = star_groups(pairs.graph(), compatible, job.cancel)
        stars = [star for star in found if star.members]
        job.raise_if_cancelled()
        ids = (videos[row].file_id for star in stars for row in (star.centre, *_rows(star)))
        sizes = {
            file_id: record.signature.size
            for file_id, record in FilesRepo(self._db).get_many(ids).items()
        }
        return [_match_group(star, videos, pairs, sizes) for star in stars]


def _picture_candidates(
    videos: Sequence[VideoSignature], bits: int, job: JobContext
) -> Iterator[tuple[int, int]]:
    """Pairs of rows (smaller first) sharing a usable sample within ``bits`` of pHash, whose
    durations agree; each pair once. See the module docstring."""
    frames = frame_index(videos)
    index = HashIndex(frames.ids, frames.hashes)
    starts = np.searchsorted(frames.videos, np.arange(len(videos) + 1), side="left")
    durations = np.array([video.duration for video in videos], dtype=np.float64)
    seen: set[tuple[int, int]] = set()
    for first in range(0, len(videos), _PROBED_TOGETHER):
        job.raise_if_cancelled()
        rows = np.arange(first, min(first + _PROBED_TOGETHER, len(videos)))
        probes = [_spread_probes(int(starts[row]), int(starts[row + 1])) for row in rows]
        owners = np.repeat(rows, [len(some) for some in probes])
        found, ids, _ = index.query_many(frames.hashes[np.concatenate(probes)], bits)
        # Each video hit once for each row, in the order of rows and then of videos.
        hits = np.unique(owners[found] * len(videos) + frames.videos[ids])
        mine, theirs = np.divmod(hits, len(videos))
        longer = np.maximum(durations[mine], durations[theirs])
        apart = np.abs(durations[mine] - durations[theirs])
        near = apart <= np.maximum(DURATION_SECONDS, DURATION_SHARE * longer)
        near &= mine != theirs
        for row, other in zip(mine[near].tolist(), theirs[near].tolist(), strict=True):
            pair = _key(row, other)
            if pair not in seen:
                seen.add(pair)
                yield pair


_PROBED_TOGETHER = 64
"""Videos whose probes are looked up in one go."""


def _spread_probes(low: int, high: int) -> NDArray[np.intp]:
    """``PROBES`` entries of the frame index spread over those of one video, ``low`` to
    ``high``; fewer when it has fewer, and none when it has none."""
    if low == high:
        return np.zeros(0, dtype=np.intp)
    return np.unique(np.rint(np.linspace(low, high - 1, PROBES)).astype(np.intp))


def _rows(star: Star) -> Iterator[int]:
    return (row for row, _ in star.members)


def _match_group(
    star: Star, videos: Sequence[VideoSignature], pairs: _Pairs, sizes: Mapping[int, int]
) -> MatchGroup:
    """The stored group: the centre first, then members with their distance to it.

    Which file is kept is not known here, so ``reclaimable_bytes`` assumes the largest stays.
    The confidence is the lowest of the members' (see :class:`_Edge`).
    """
    members = [MatchMember(videos[star.centre].file_id, 0.0, {"centre": True})]
    confidences = []
    for row, distance in star.members:
        edge = pairs.edges[_key(row, star.centre)]
        sign = 1.0 if star.centre < row else -1.0
        members.append(MatchMember(videos[row].file_id, round(distance, 3), edge.evidence(sign)))
        confidences.append(edge.confidence)
    member_sizes = [sizes.get(member.file_id, 0) for member in members]
    return MatchGroup(
        kind=MatchKind.SIMILAR_VIDEO,
        members=tuple(members),
        confidence=round(max(0.0, min(confidences)), 3),
        reclaimable_bytes=sum(member_sizes) - max(member_sizes),
    )


def _checked(groups: Iterable[MatchGroup], job: JobContext) -> Iterator[MatchGroup]:
    """The groups, stopping the store (and keeping the previous run) on cancel."""
    for group in groups:
        job.raise_if_cancelled()
        yield group
    job.raise_if_cancelled()
