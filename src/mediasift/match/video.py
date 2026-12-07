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
   index like the picture's does not exist for sound under another picture. Each pair is
   first checked by :func:`may_share_sound`, which counts the differing bits at all 45
   offsets at once and rules out a pair only when no offset could pass; the few pairs left
   are compared by :func:`audio_fp.compare`. A library with many videos of one length still
   pays for every pair in the window, a few tens of microseconds each for short videos.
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
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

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
from mediasift.jobs.context import JobContext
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
    """Confirmed pairs by (smaller row, larger row), and the counts of the work done."""

    edges: dict[tuple[int, int], _Edge] = field(default_factory=dict)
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
            stage.advance(len(videos))

    def _sound_pairs(
        self, videos: Sequence[VideoSignature], pairs: _Pairs, job: JobContext
    ) -> None:
        """Compare the sound of every pair within ``SOUND_DURATION``, in order of duration."""
        order = sorted(range(len(videos)), key=lambda row: videos[row].duration)
        durations = [videos[row].duration for row in order]
        window = _SoundWindow(self._db, [videos[row].file_id for row in order])
        bits = self.thresholds.bits
        with job.stage(STAGE_SOUND, len(order)) as stage:
            for at, row in enumerate(order):
                job.raise_if_cancelled()
                window.forget_before(at)
                mine = window.get(at)
                stage.advance()
                if mine is None:
                    continue
                pairs.with_sound.add(row)
                later = at + 1
                while later < len(order) and durations[later] - durations[at] <= SOUND_DURATION:
                    theirs = window.get(later)
                    if theirs is not None:
                        self._compare_sound(
                            videos, pairs, (row, order[later]), (mine, theirs), bits
                        )
                    later += 1

    def _compare_sound(
        self,
        videos: Sequence[VideoSignature],
        pairs: _Pairs,
        rows: tuple[int, int],
        sounds: tuple[Fingerprint, Fingerprint],
        bits: int,
    ) -> None:
        if rows[0] > rows[1]:
            rows, sounds = (rows[1], rows[0]), (sounds[1], sounds[0])
        pairs.sound_compared += 1
        edge = pairs.edges.get(rows)
        if edge is None and not may_share_sound(*sounds):
            return
        found = compare(*sounds, max_offset=SOUND_MAX_OFFSET)
        if edge is not None:
            edge.sound = found
        elif found is not None and same_sound(found):
            picture = picture_match(videos[rows[0]], videos[rows[1]], bits)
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

        stars = [star for star in star_groups(pairs.graph(), compatible) if star.members]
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
    seen: set[tuple[int, int]] = set()
    for row, video in enumerate(videos):
        job.raise_if_cancelled()
        low, high = int(starts[row]), int(starts[row + 1])
        if low == high:
            continue
        probes = np.unique(np.rint(np.linspace(low, high - 1, PROBES)).astype(np.intp))
        hit: set[int] = set()
        for probe in probes:
            ids, _ = index.query(frames.hashes[probe], bits)
            hit.update(np.unique(frames.videos[ids]).tolist())
        for other in sorted(hit - {row}):
            pair = _key(row, other)
            if pair not in seen and durations_agree(video.duration, videos[other].duration):
                seen.add(pair)
                yield pair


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
