"""Clips inside longer videos: a part cut out and shared, or a trimmed copy, and where it is.

A clip shows, sample for sample, what the longer video shows from some moment on, at the same
speed. The video signatures (``hashing/video.py``) sample both every half second by time, so a
clip's sample at ``t`` looks like the long video's sample at ``t + offset`` for one offset.

The pipeline:

1. Signatures and sound fingerprints are computed where they are lacking, so a second run
   decodes nothing.
2. **Offset voting.** Every usable sample of every video goes into one ``HashIndex`` over the
   pHash (``frame_index``). For each video taken as the clip, up to ``VOTE_SAMPLES`` of its
   usable samples, spread over its length, are looked up within the threshold; every sample
   of a longer video found that way (dHash within the threshold too) votes for the offset
   ``t_long - t_clip``, binned at the sampling interval. A sample votes at most once per
   bin, and a bin is scored together with its two neighbours, because a clip cut between two
   samples lines up with both. A pair is a candidate when its best bin has votes from at
   least ``VOTE_SHARE`` of the samples looked up. Any subset of a clip's samples votes for
   the same offset, so looking up a spread of them is enough, and costs the same for a clip
   of an hour as for one of a minute.
3. **Confirming.** For each candidate, every usable sample of the clip is compared with the
   long video's sample nearest to ``t + offset`` (:func:`agreement`, the pairing of
   ``aligned_distances``), for each offset the votes near the best bin named. Both hashes
   must be within the threshold. The pair is a clip when ``CONFIRM_SHARE`` of the samples
   agree, and ``PART_SHARE`` in each third of the clip (start, middle and end).
   **Speed must be 1:** a copy played faster or slower lines up at one moment only and
   drifts away from it, so it fails at one end; when its scenes are long or the clip short,
   the drift can stay inside the scenes, and :func:`drifts` tries other speeds: a pair that
   fits clearly better at one of them is a sped-up or slowed copy, not a clip.
   The offset is the middle of the earliest run of offsets that agree best; it is good to
   about a sample interval, since a sample shows the frame up to a quarter second after it.
4. **Groups.** A clip pairs with the video it fits most closely (the mean distance of its
   samples), the longest of those it fits equally well: a copy played a little slower is
   longer and, for a clip of two or three seconds, agrees everywhere too, only less closely.
   When that container is itself a clip of a longer video, the clip moves up to it, its
   range added to the container's (evidence ``via``): so a clip of a clip ends in the
   longest container found. Clips of whole copies of one video (same length, lined up at
   the start) are gathered in one of them, so one video's clips are one group. The long
   video is the centre of its group; every clip is a member with its range ``start`` and
   ``end`` in seconds of the centre.

What is not reported:

* Videos whose lengths are within ``max(SAME_LENGTH_SECONDS, SAME_LENGTH_SHARE)`` of each
  other: whole-video copies are the whole-video matcher's (``match/video.py``). Its
  tolerance is imported from there.
* Clips shorter than ``min_clip_seconds`` or with fewer than ``MIN_SAMPLES`` usable samples:
  too little evidence.
* **A clip found only by its sound.** Music beds, jingles and ringtones repeat across
  unrelated videos, and a short stretch of the same song says nothing about the picture.
  When both have sound, whether the clip's sound is found in the long video at the same
  offset is recorded as evidence (``sound``), nothing more.
* Low-detail samples (black frames, fades, flat title cards) never vote and are never
  compared: their hashes are noise.

**Common pictures.** A sample whose look-up finds samples in more than ``COMMON_VIDEOS``
videos (a channel logo, a title card, a black frame that slipped past the low-detail flag)
is dropped from the vote, so one such picture cannot make thousands of candidate pairs. A
clip that is all common pictures is then not found: too little evidence of where it is.

**Limits.** Ranges are good to about half a second (two samples a second). A clip of two or
three seconds cannot tell its video from a copy of it played a little slower or faster: over
so few samples the drift stays inside the scenes. With the original present the clip goes to
the one it fits more closely, which on generated sets was the original for clips of 3.2 s
and more, and for most shorter ones; alone with such a copy, a short clip may be reported in
it. The samples of a video (up to ``VOTE_SAMPLES``) are looked up in one go.
"""

from __future__ import annotations

import dataclasses
import logging
import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import MatchGroup, MatchKind, MatchMember
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.hashing.audio_fp import (
    AudioFingerprintSummary,
    Fingerprint,
    compare,
    ensure_audio_fingerprints,
    load_fingerprints,
    sound_within,
)
from mediasift.hashing.video import (
    VideoFeatureSummary,
    VideoSignature,
    ensure_video_features,
    frame_index,
    load_video_signatures,
    nearest_samples,
)
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.match.index import HashIndex
from mediasift.match.video import DURATION_SECONDS, DURATION_SHARE, durations_agree

log = logging.getLogger(__name__)

STAGE_CLIPS = "finding clips"
STAGE_GROUPS = "grouping clips"

DEFAULT_THRESHOLD = 10
"""Bits a clip's sample may differ from the long video's, on pHash and on dHash each.

Measured on generated videos (``tests/hashing/test_video_signatures.py``): copies differ by
at most 4 bits per usable sample (5 with ffmpeg 6.1), unrelated videos by at least 21 on
dHash and 24 on pHash (18 once in an earlier run). 10 is twice the worst copy and 8 bits
short of the closest unrelated sample; a clip also needs most of its samples to agree."""
MAX_THRESHOLD = 16
"""Beyond this, samples of unrelated videos (18 bits at the closest measured) begin to agree."""

MIN_CLIP_SECONDS = 2.0
MIN_SAMPLES = 4
"""Fewest usable samples a clip must have compared: two seconds at the usual interval."""

VOTE_SAMPLES = 48
"""Samples of a clip looked up in the index; spread over its length."""
VOTE_SHARE = 0.5
"""Share of the looked-up samples that must vote for the best offset (with its neighbours)."""
CONFIRM_SHARE = 0.8
"""Share of the compared samples that must agree at the offset found."""
PART_SHARE = 0.6
"""Share that must agree in each third of the clip, so a drifting copy fails at one end."""
PARTS = 3

OTHER_SPEEDS = (0.5, 2 / 3, 0.75, 0.8, 0.9, 1.1, 1.25, 4 / 3, 1.5, 2.0)
"""Playback speeds tried against speed 1: a clip must not fit one of them clearly better."""
SPEED_GAIN = 0.5
"""A pair is a drifting copy when another speed leaves at most this share of the samples that
disagree at speed 1 (and agrees with more): it explains the disagreement away."""
SPEED_COMPARED = 0.75
"""Another speed must compare at least this share of the samples speed 1 compared."""
SPEED_BITS = 0.25
SPEED_CLOSER = 0.75
"""Another speed that brings the mean distance down by ``SPEED_BITS`` bits and to
``SPEED_CLOSER`` of speed 1's fits clearly better (see :func:`drifts`)."""
SPEED_SHIFT = 1.0
SPEED_STEPS = 4
"""When another speed is tried, the middle of the clip is moved up to ``SPEED_SHIFT`` seconds
either way, in steps of a ``SPEED_STEPS``-th of its sample interval: stretched samples fall
between the long video's, and half-interval steps missed the true fit of a 1.25x copy."""
CLOSE_SHARE = 0.1
CLOSE_BITS = 0.1
"""Containers a clip is confirmed in that agree within ``CLOSE_SHARE`` of the best share and
fit within ``CLOSE_BITS`` of the closest mean distance count as equally good: the longest of
them wins (see :meth:`ClipMatcher._confirmed`)."""

COMMON_VIDEOS = 64
"""A sample whose look-up finds more videos than this is a common picture and does not vote."""
MAX_CANDIDATES = 16
"""Longer videos confirmed for one clip at most, the best-voted first."""

SAME_LENGTH_SECONDS = DURATION_SECONDS
SAME_LENGTH_SHARE = DURATION_SHARE
"""Lengths within ``max(SAME_LENGTH_SECONDS, SAME_LENGTH_SHARE * longer)`` are left to the
whole-video matcher: its own tolerance for "the same length", imported so the two never drift."""

SOUND_OFFSET_SLACK = 1.0
"""Seconds the sound's best offset may be from the picture's for the sound to agree."""

_F64 = NDArray[np.float64]
_Ints = NDArray[np.intp]


def same_length(a: float, b: float) -> bool:
    """True when two durations are close enough to be one video's, for the whole-video matcher."""
    return durations_agree(a, b)


# --------------------------------------------------------------------------- one pair


@dataclass(frozen=True, slots=True)
class Agreement:
    """How a clip's samples agree with a long video's at one offset.

    ``compared``: usable samples of the clip with a sample of the long video at that moment
    (a low-detail partner counts as a disagreement: a picture against a black frame).
    ``agreed``: of those, the ones within the threshold on both hashes. ``parts``: the share
    that agreed in each third of the compared samples, in time order. ``bits``: the mean
    distance of the compared samples, the average of pHash and dHash, each sample counted
    at most ``threshold + 1`` (a low-detail partner counts that much): how closely they fit.
    """

    offset: float
    compared: int
    agreed: int
    parts: tuple[float, ...]
    bits: float

    @property
    def share(self) -> float:
        return self.agreed / self.compared if self.compared else 0.0

    def confirms(self) -> bool:
        """Enough samples, enough of them agree, and they agree at the start, middle and end."""
        return (
            self.compared >= MIN_SAMPLES
            and self.share >= CONFIRM_SHARE
            and all(part >= PART_SHARE for part in self.parts)
        )


def agreement(
    short: VideoSignature,
    long: VideoSignature,
    offset: float,
    threshold: int,
    *,
    speed: float = 1.0,
) -> Agreement:
    """Compare every usable sample of ``short`` with ``long``'s at ``t + offset``.

    With another ``speed``, the clip is stretched about its middle: the sample at ``t`` is
    compared with ``long``'s at ``offset + m + speed * (t - m)``, ``m`` being half its length.
    """
    rows = np.flatnonzero(short.usable)
    middle = short.duration / 2
    partners = nearest_samples(long, offset + middle + speed * (short.times[rows] - middle))
    inside = partners >= 0
    rows, partners = rows[inside], partners[inside]
    phash = np.bitwise_count(short.phash[rows] ^ long.phash[partners])
    dhash = np.bitwise_count(short.dhash[rows] ^ long.dhash[partners])
    detail = long.usable[partners]
    agreed = (phash <= threshold) & (dhash <= threshold) & detail
    worst = threshold + 1
    bits = np.where(detail, np.minimum((phash + dhash) / 2, worst), worst)
    parts = tuple(float(part.mean()) for part in np.array_split(agreed, PARTS) if len(part))
    mean = float(bits.mean()) if len(bits) else float(worst)
    return Agreement(offset, len(rows), int(agreed.sum()), parts, mean)


def best_offset(
    short: VideoSignature, long: VideoSignature, offsets: Sequence[float], threshold: int
) -> Agreement | None:
    """The offset among ``offsets`` that confirms the clip best, refined; None if none does.

    The best is the most agreeing samples; offsets one sample apart that tie with it form a
    run (a clip cut between two samples lines up with both), and the middle of the earliest
    run is the offset reported. Later runs are ignored: in a video that repeats itself the
    clip fits several places, and the first is as true as any. A pair that :func:`drifts`
    is not a clip.
    """
    tried = [agreement(short, long, offset, threshold) for offset in sorted(set(offsets))]
    good = [a for a in tried if a.confirms() and _within(short, long, a.offset)]
    if not good:
        return None
    top = max(a.agreed for a in good)
    best = [a for a in good if a.agreed == top]
    run = [best[0]]
    for nxt in best[1:]:
        if nxt.offset - run[-1].offset > short.interval + 1e-6:
            break
        run.append(nxt)
    fits = min(run, key=lambda a: a.bits)
    found = dataclasses.replace(fits, offset=sum(a.offset for a in run) / len(run))
    return None if drifts(short, long, fits, threshold) else found


def drifts(short: VideoSignature, long: VideoSignature, found: Agreement, threshold: int) -> bool:
    """True when the clip fits ``long`` clearly better played faster or slower.

    A copy at another speed agrees with the original at one moment and drifts away from it;
    with long scenes or a short clip the drift stays inside the scenes, and most samples or
    all of them still agree at speed 1, only less closely. Stretched to its true speed it
    fits better, which gives it away by either of two signs:

    * another speed leaves at most ``SPEED_GAIN`` of speed 1's disagreements (and agrees with
      more samples): it explains the disagreements away;
    * another speed agrees with as many samples and brings the mean distance (``bits``) down
      by ``SPEED_BITS`` and to at most ``SPEED_CLOSER`` of speed 1's.

    A clip at speed 1 shows neither: copies differ by a few bits, and stretching it only
    pairs samples further apart in time. Measured on generated videos: copies at 1.25x and
    0.8x came 0.5 to 2.3 bits closer at their true speed, clips at speed 1 at most 0.01.
    """
    shifts = np.arange(-SPEED_SHIFT, SPEED_SHIFT + 1e-9, short.interval / SPEED_STEPS)
    enough = max(MIN_SAMPLES, math.ceil(SPEED_COMPARED * found.compared))
    missed = 1.0 - found.share
    closer = min(found.bits - SPEED_BITS, found.bits * SPEED_CLOSER)
    for speed in OTHER_SPEEDS:
        for shift in shifts:
            other = agreement(short, long, found.offset + float(shift), threshold, speed=speed)
            if other.compared < enough:
                continue
            if other.share > found.share and 1.0 - other.share <= SPEED_GAIN * missed:
                return True
            if other.share >= found.share and other.bits <= closer:
                return True
    return False


def _within(short: VideoSignature, long: VideoSignature, offset: float) -> bool:
    """The clip lies inside the long video, give or take one of the long video's samples."""
    slack = max(short.interval, long.interval)
    return offset >= -slack and offset + short.duration <= long.duration + slack


# --------------------------------------------------------------------------- voting


@dataclass(frozen=True, slots=True)
class _Library:
    """The signatures and the index over their usable samples."""

    signatures: Sequence[VideoSignature]
    index: HashIndex
    videos: _Ints
    times: _F64
    dhash: NDArray[np.uint64]
    durations: _F64
    intervals: _F64

    @classmethod
    def of(cls, signatures: Sequence[VideoSignature]) -> _Library:
        frames = frame_index(signatures)
        starts = np.cumsum([0, *(len(s) for s in signatures)])[:-1].astype(np.intp)
        every = (
            np.concatenate([s.dhash for s in signatures]) if signatures else np.zeros(0, np.uint64)
        )
        return cls(
            signatures=signatures,
            index=HashIndex(frames.ids, frames.hashes),
            videos=frames.videos,
            times=frames.times,
            dhash=every[starts[frames.videos] + frames.samples] if len(frames) else every,
            durations=np.array([s.duration for s in signatures], dtype=np.float64),
            intervals=np.array([s.interval for s in signatures], dtype=np.float64),
        )


@dataclass(frozen=True, slots=True)
class _Votes:
    """What the look-ups of one clip's samples found: one entry per (sample, hit)."""

    rows: _Ints
    videos: _Ints
    offsets: _F64
    looked_up: int
    common: int


@dataclass(frozen=True, slots=True)
class Candidate:
    """A longer video that a clip's samples voted for, and the offsets near the best bin."""

    video: int
    votes: int
    offsets: tuple[float, ...]


def _spread(rows: _Ints, count: int) -> _Ints:
    """At most ``count`` of ``rows``, evenly spread."""
    if len(rows) <= count:
        return rows
    picks = np.unique(np.rint(np.linspace(0, len(rows) - 1, count)).astype(np.intp))
    spread: _Ints = rows[picks]
    return spread


def _look_up(library: _Library, clip: int, threshold: int) -> _Votes:
    """Look up a spread of the clip's usable samples; keep the hits in longer videos."""
    short = library.signatures[clip]
    longer = library.durations > short.duration
    longer &= np.abs(library.durations - short.duration) > np.maximum(
        SAME_LENGTH_SECONDS, SAME_LENGTH_SHARE * library.durations
    )
    if not longer.any():
        nothing = np.zeros(0, dtype=np.intp)
        return _Votes(nothing, nothing, np.zeros(0), 0, 0)
    rows = _spread(np.flatnonzero(short.usable), VOTE_SAMPLES)
    owners, ids, _ = library.index.query_many(short.phash[rows], threshold)
    videos = library.videos[ids]
    # How many different videos each sample was seen in; ids of one video lie together.
    first = np.ones(len(ids), dtype=np.bool_)
    first[1:] = (owners[1:] != owners[:-1]) | (videos[1:] != videos[:-1])
    common = np.bincount(owners[first], minlength=len(rows)) > COMMON_VIDEOS
    keep = np.flatnonzero(~common[owners] & longer[videos])
    asked = rows[owners[keep]]
    alike = np.bitwise_count(library.dhash[ids[keep]] ^ short.dhash[asked]) <= threshold
    keep, asked = keep[alike], asked[alike]
    return _Votes(
        rows=asked,
        videos=videos[keep],
        offsets=library.times[ids[keep]] - short.times[asked],
        looked_up=len(rows) - int(common.sum()),
        common=int(common.sum()),
    )


def candidates(library: _Library, clip: int, threshold: int) -> tuple[list[Candidate], _Votes]:
    """Longer videos whose best offset bin (with its neighbours) has enough votes."""
    found = _look_up(library, clip, threshold)
    if not len(found.rows) or found.looked_up < MIN_SAMPLES:
        return [], found
    rows, videos, offsets = found.rows, found.videos, found.offsets
    width = np.maximum(library.intervals[videos], library.signatures[clip].interval)
    bins = np.rint(offsets / width).astype(np.int64)
    # Each vote counts for its bin and both neighbours; a sample votes once per bin.
    spread_videos = np.repeat(videos, 3)
    spread_bins = (bins[:, None] + np.array([-1, 0, 1])).reshape(-1)
    spread_rows = np.repeat(rows, 3)
    keys = np.unique(np.stack([spread_videos, spread_bins, spread_rows]), axis=1)
    pairs, counts = np.unique(keys[:2], axis=1, return_counts=True)
    needed = max(MIN_SAMPLES, math.ceil(VOTE_SHARE * found.looked_up))
    best: dict[int, tuple[int, int]] = {}
    for video, centre, count in zip(pairs[0], pairs[1], counts, strict=True):
        # Bins come sorted, so the first of equal counts is the earliest offset.
        if count >= needed and count > best.get(int(video), (0, 0))[0]:
            best[int(video)] = (int(count), int(centre))
    chosen = []
    for video, (count, centre) in best.items():
        near = (videos == video) & (np.abs(bins - centre) <= 1)
        chosen.append(Candidate(video, count, tuple(np.unique(np.round(offsets[near], 3)))))
    chosen.sort(key=lambda c: (-c.votes, -library.durations[c.video], c.video))
    return chosen[:MAX_CANDIDATES], found


# --------------------------------------------------------------------------- the matcher


@dataclass(frozen=True, slots=True)
class Clip:
    """A confirmed clip: ``short`` is inside ``long`` from ``offset`` seconds on."""

    short: int
    long: int
    offset: float
    agreed: float
    compared: int
    bits: float
    via: tuple[int, ...] = ()


@dataclass(slots=True)
class Found:
    """What :meth:`ClipMatcher.find` found: each clip's container, by position, and counts."""

    clips: dict[int, Clip] = field(default_factory=dict)
    candidates: int = 0
    common_samples: int = 0


@dataclass(frozen=True, slots=True)
class ClipResult:
    """Counts of a finished run. The groups themselves are in the library.

    ``common_samples``: looked-up samples dropped as common pictures (see the docstring).
    """

    run: MatchRun
    groups: int
    clips: int
    reclaimable_bytes: int
    videos: int
    candidates: int
    common_samples: int
    features: VideoFeatureSummary = field(default_factory=VideoFeatureSummary)
    sound: AudioFingerprintSummary = field(default_factory=AudioFingerprintSummary)


class ClipMatcher:
    """Finds videos that are part of a longer video, and where in it; see the module docstring."""

    name = "video_clip"
    version = 1

    def __init__(
        self,
        db: Database,
        *,
        threshold: int = DEFAULT_THRESHOLD,
        min_clip_seconds: float = MIN_CLIP_SECONDS,
        workers: int = 0,
    ) -> None:
        if not 0 <= threshold <= MAX_THRESHOLD:
            raise ValueError(f"the threshold is between 0 and {MAX_THRESHOLD}, not {threshold}")
        if not (math.isfinite(min_clip_seconds) and min_clip_seconds > 0):
            raise ValueError("the shortest clip must be a positive number of seconds")
        self._db = db
        self.threshold = threshold
        self.min_clip_seconds = min_clip_seconds
        self._workers = workers

    def run(self, job: JobContext) -> ClipResult:
        """Compute lacking features, find clips, and replace the stored clip groups.

        A cancelled run leaves the previous groups as they were and keeps the features.
        """
        features = ensure_video_features(self._db, job, workers=self._workers)
        sound = ensure_audio_fingerprints(self._db, job, workers=self._workers)
        signatures = load_video_signatures(self._db, job)
        found = self.find(signatures, job)
        with job.stage(STAGE_GROUPS) as stage:
            groups = self._groups(signatures, found.clips, job)
            stage.advance(len(groups))
            job.raise_if_cancelled()
            run = MatchesRepo(self._db).replace_run(
                MatchKind.VIDEO_CLIP,
                _checked(groups, job),
                matcher=self.name,
                matcher_version=self.version,
                params={"threshold": self.threshold, "min_clip_seconds": self.min_clip_seconds},
            )
        result = ClipResult(
            run=run,
            groups=len(groups),
            clips=sum(len(group.members) - 1 for group in groups),
            reclaimable_bytes=sum(group.reclaimable_bytes for group in groups),
            videos=len(signatures),
            candidates=found.candidates,
            common_samples=found.common_samples,
            features=features,
            sound=sound,
        )
        log.info(
            "video clips: %d clips in %d groups among %d videos (%d candidate pairs, %d common"
            " samples left out); threshold %d",
            result.clips,
            result.groups,
            result.videos,
            result.candidates,
            result.common_samples,
            self.threshold,
        )
        return result

    def find(self, signatures: Sequence[VideoSignature], job: JobContext) -> Found:
        """Each clip's container, by position in ``signatures`` (chains not yet resolved)."""
        library = _Library.of(signatures)
        found = Found()
        with job.stage(STAGE_CLIPS, len(signatures)) as stage:
            for clip, short in enumerate(signatures):
                job.raise_if_cancelled()
                stage.advance()
                if not self._may_be_clip(short):
                    continue
                pairs, votes = candidates(library, clip, self.threshold)
                found.candidates += len(pairs)
                found.common_samples += votes.common
                confirmed = self._confirmed(library, clip, pairs)
                if confirmed is not None:
                    found.clips[clip] = confirmed
        return found

    def _may_be_clip(self, short: VideoSignature) -> bool:
        return short.duration >= self.min_clip_seconds and int(short.usable.sum()) >= MIN_SAMPLES

    def _confirmed(self, library: _Library, clip: int, pairs: list[Candidate]) -> Clip | None:
        """The container the clip fits best; the longest of those that fit equally well.

        Fit first: a short clip (two or three seconds) cannot tell its original from a copy
        played 1.25 times slower, which is longer and agrees at every sample, only less
        closely (measured: 0.3 to 1.5 bits further on average). Equal fits (``CLOSE_SHARE``,
        ``CLOSE_BITS``) are the same frames, such as the original and a remuxed copy, or a
        long video and a clip of it that also holds this clip: the longest wins. A clip that
        fits a clip of a longer video best moves up to that one in :func:`resolve_chains`.
        Ties: the better agreement, then the earlier video.
        """
        short = library.signatures[clip]
        confirmed = []
        for candidate in pairs:
            long = library.signatures[candidate.video]
            found = best_offset(short, long, candidate.offsets, self.threshold)
            if found is not None:
                confirmed.append(
                    Clip(
                        clip, candidate.video, found.offset, found.share, found.compared, found.bits
                    )
                )
        if not confirmed:
            return None
        share = max(c.agreed for c in confirmed)
        fair = [c for c in confirmed if c.agreed >= share - CLOSE_SHARE]
        bits = min(c.bits for c in fair)
        close = [c for c in fair if c.bits <= bits + CLOSE_BITS]
        return min(close, key=lambda c: (-library.durations[c.long], -c.agreed, c.bits, c.long))

    # --- groups ---

    def _groups(
        self, signatures: Sequence[VideoSignature], clips: Mapping[int, Clip], job: JobContext
    ) -> list[MatchGroup]:
        resolved = merge_copies(signatures, resolve_chains(clips), self.threshold, job.cancel)
        by_centre: dict[int, list[Clip]] = {}
        for clip in resolved:
            by_centre.setdefault(clip.long, []).append(clip)
        job.raise_if_cancelled()
        ids = [s.file_id for s in signatures]
        members = [ids[clip.short] for clip in resolved]
        sizes = {
            file_id: record.signature.size
            for file_id, record in FilesRepo(self._db).get_many(members).items()
        }
        prints = load_fingerprints(self._db, {*members, *(ids[c] for c in by_centre)})
        groups = []
        for centre, inside in sorted(by_centre.items(), key=lambda item: ids[item[0]]):
            job.raise_if_cancelled()
            inside.sort(key=lambda clip: (clip.offset, ids[clip.short]))
            groups.append(_match_group(signatures, centre, inside, sizes, prints))
        return groups


def merge_copies(
    signatures: Sequence[VideoSignature],
    clips: Sequence[Clip],
    threshold: int,
    cancel: CancelToken | None = None,
) -> list[Clip]:
    """Clips whose containers are whole copies of each other moved to one of them.

    Clips of one video fit its copies about equally well, so which copy fits closest is
    down to noise, and the clips of one video would split over several groups. Containers of
    about the same length (:func:`same_length`) that line up at the start (within a sample,
    at speed 1, as :func:`best_offset` confirms a clip) are one video here: their clips go
    to the longest (then the first by file id), their offsets moved by the offset between
    the copies, and the copy they came from added to ``via``. Whole copies themselves are
    left to the whole-video matcher.
    """
    asked = cancel if cancel is not None else CancelToken()
    order = sorted({clip.long for clip in clips}, key=lambda v: (-signatures[v].duration, v))
    home: dict[int, tuple[int, float]] = {}
    kept: list[int] = []
    for centre in order:
        mine = signatures[centre]
        asked.raise_if_cancelled()
        for other in reversed(kept):  # closest in length first, until past the tolerance
            theirs = signatures[other]
            if not same_length(mine.duration, theirs.duration):
                break
            nearby = [-mine.interval, 0.0, mine.interval]
            found = best_offset(mine, theirs, nearby, threshold)
            if found is not None:
                home[centre] = (other, found.offset)
                break
        else:
            kept.append(centre)
    moved = []
    for clip in clips:
        if clip.long in home:
            target, shift = home[clip.long]
            clip = dataclasses.replace(
                clip, long=target, offset=clip.offset + shift, via=(*clip.via, clip.long)
            )
        moved.append(clip)
    return moved


def resolve_chains(clips: Mapping[int, Clip]) -> list[Clip]:
    """Every clip moved up to the top of its chain of containers, in the order given.

    When a clip's container is itself a clip of a longer video, the clip is placed in that
    one, its offset added to the container's, its agreement the lowest along the way, and
    ``via`` naming the containers passed. Each container is strictly longer than its clip,
    so a chain ends. No video is then both a centre and a member.
    """
    resolved = []
    for clip in clips.values():
        offset, agreed = clip.offset, clip.agreed
        via: list[int] = []
        current = clip
        while current.long in clips:
            via.append(current.long)
            current = clips[current.long]
            offset += current.offset
            agreed = min(agreed, current.agreed)
        resolved.append(
            dataclasses.replace(
                clip, long=current.long, offset=offset, agreed=agreed, via=tuple(via)
            )
        )
    return resolved


def _match_group(
    signatures: Sequence[VideoSignature],
    centre: int,
    clips: list[Clip],
    sizes: Mapping[int, int],
    prints: Mapping[int, Fingerprint],
) -> MatchGroup:
    """The stored group: the long video first, then each clip with its range in it.

    Centre evidence: ``centre`` (True) and ``duration``. A clip's: ``start`` and ``end`` in
    seconds of the centre, ``agreed`` (share of its samples that agreed; its ``distance`` is
    the rest), ``samples`` compared, ``bits`` (their mean distance), ``sound`` (see
    :func:`_sound`) and, when it was placed through other videos, ``via`` (their file ids).
    The clips' sizes are reclaimable: the long video holds their pictures.
    """
    long = signatures[centre]
    members = [MatchMember(long.file_id, 0.0, {"centre": True, "duration": _r(long.duration)})]
    for clip in clips:
        short = signatures[clip.short]
        evidence: dict[str, object] = {
            "start": _r(max(0.0, clip.offset)),
            "end": _r(min(long.duration, clip.offset + short.duration)),
            "agreed": _r(clip.agreed),
            "samples": clip.compared,
            "bits": _r(clip.bits),
            **_sound(prints.get(short.file_id), prints.get(long.file_id), clip.offset),
        }
        if clip.via:
            evidence["via"] = [signatures[v].file_id for v in clip.via]
        members.append(MatchMember(short.file_id, _r(1.0 - clip.agreed), evidence))
    return MatchGroup(
        kind=MatchKind.VIDEO_CLIP,
        members=tuple(members),
        confidence=_r(min(clip.agreed for clip in clips)),
        reclaimable_bytes=sum(sizes.get(signatures[c.short].file_id, 0) for c in clips),
    )


def _sound(short: Fingerprint | None, long: Fingerprint | None, offset: float) -> dict[str, object]:
    """Whether the clip's sound is in the long video at the picture's offset.

    ``sound``: ``same`` or ``different``; ``none`` when either has no sound; ``unknown`` when
    a fingerprint is missing (ffmpeg was not available, or the sound could not be decoded).
    """
    if short is None or long is None:
        return {"sound": "unknown"}
    if not short.has_sound or not long.has_sound:
        return {"sound": "none"}
    found = compare(short, long, max_offset=None)
    same = (
        sound_within(found)
        and found is not None
        and abs(found.offset - offset) <= SOUND_OFFSET_SLACK
    )
    evidence: dict[str, object] = {"sound": "same" if same else "different"}
    if found is not None:
        evidence |= {"sound_ber": _r(found.ber), "sound_offset": _r(found.offset)}
    return evidence


def _r(value: float) -> float:
    return round(float(value), 3)


def _checked(groups: Iterable[MatchGroup], job: JobContext) -> Iterator[MatchGroup]:
    """The groups, stopping the store (and keeping the previous run) on cancel."""
    for group in groups:
        job.raise_if_cancelled()
        yield group
    job.raise_if_cancelled()
