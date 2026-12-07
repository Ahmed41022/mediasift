"""Video signatures: small perceptual hashes of frames sampled by time, for finding copies.

A video's signature is a table of samples, one row per moment:

* **Sampling by time.** ffmpeg's ``fps`` filter takes one picture for each of the times
  ``0, i, 2i, ...`` seconds (an interval ``i``), whatever the file's frame rate. A copy at
  another frame rate, one with a variable rate or with dropped frames therefore gives
  samples at the same moments, and two signatures can be lined up by their times alone.
  (The filter rounds frame times to the nearest sample, so the picture of the sample at
  ``t`` is the last frame before ``t + i / 2``: the same for every copy.)
* **The rule** (:func:`sample_interval`): every ``SAMPLE_INTERVAL`` (half a second) up to
  ``MAX_SAMPLES`` samples, that is, for videos up to an hour. The clip finder must place a
  clip within a second, which needs at least two samples a second. Longer recordings take a
  whole multiple of half a second, the smallest that keeps the count at ``MAX_SAMPLES``: a
  four-hour recording is sampled every 2 s and its signature is about 150 kB. Whole
  multiples keep the samples of most copies on the same grid. When the length is unknown or
  wrong, a recording that gives more than ``SAMPLE_LIMIT`` samples drops every other one
  (doubling the interval) as often as needed.
* **Frames** come from ffmpeg upright (the display rotation applied), area-scaled to
  ``FRAME_SIDE`` x ``FRAME_SIDE`` 8-bit gray: exactly the working grid the picture hashes of
  :mod:`hashing.perceptual` are made from. Each sample keeps a 64-bit pHash and dHash
  computed by those same functions.
* **Low detail.** Black frames, fades and flat title cards have almost no structure, and
  their hashes are noise that would match each other. A sample whose gray grid has a
  standard deviation below ``LOW_DETAIL_STD`` is flagged; :attr:`VideoSignature.usable`
  is False for it and nothing here counts it as evidence either way.

Stored as one feature, ``vframes``, per video (:meth:`VideoSignature.to_bytes`): a header
(duration and interval as float64 seconds, sample count as uint32), then the columns: times
in milliseconds (uint32), pHash and dHash (uint64), flags (uint8), all big-endian. About 21
bytes a sample: 1.3 kB for a 30-second video.

Stability: the filter chain names its scale algorithm (``area``) and pixel format (``gray``),
so the pixels do not depend on ffmpeg's defaults; a different ffmpeg build can still decode
or scale a few pixels differently and change some bits, so signatures stored by one ffmpeg
and computed by another may be a few bits further apart than two from the same build.
``VIDEO_VERSION`` must be bumped whenever anything here changes what is
stored: the sampling rule, the frame size, the hashes, the low-detail test or the format.
"""

from __future__ import annotations

import logging
import math
import os
import struct
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import FileRecord, MediaType
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.hashing.perceptual import LOW_DETAIL_STD, WORK, dhash_bits, phash_bits
from mediasift.hashing.store import FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

FEATURE_FRAMES = "vframes"
VIDEO_VERSION = 1
"""Version of the stored signature; see the module docstring for when to bump it."""
VERSIONS: Mapping[str, int] = {FEATURE_FRAMES: VIDEO_VERSION}

STAGE_VIDEOS = "video signatures"
STAGE_LOAD = "loading video signatures"

SAMPLE_INTERVAL = 0.5
"""Seconds between samples of videos up to ``MAX_SAMPLES * SAMPLE_INTERVAL`` (an hour)."""
MAX_SAMPLES = 7200
"""Samples of a long recording, which is sampled less often instead of growing."""
SAMPLE_LIMIT = 2 * MAX_SAMPLES
"""More samples than this (a wrong or missing length) halves the samples kept, repeatedly."""

FRAME_SIDE = WORK
"""Frames are decoded to this square gray grid, the one the picture hashes work on."""

VIDEO_WORKERS = 2
"""Files decoded at once by default. Decoding is heavy and ffmpeg uses threads itself."""
MAX_DECODER_THREADS = 8
"""Most decoder threads for one file. Beyond this a decoder gains little."""

MISSING = -1
"""Distance of a sample that has no usable partner in the other video."""

_FLAG_LOW_DETAIL = 1
_HEADER = struct.Struct(">ddI")
_BYTES_PER_SAMPLE = 4 + 8 + 8 + 1

_F64 = NDArray[np.float64]
_U64 = NDArray[np.uint64]
_Rows = NDArray[np.intp]


# --------------------------------------------------------------------------- signatures


@dataclass(frozen=True, slots=True, eq=False)
class VideoSignature:
    """The samples of one video, by row: ``times`` (seconds, strictly increasing), ``phash``
    and ``dhash``, and ``usable`` (False for low-detail frames, whose hashes are noise).

    ``duration`` is the video's length in seconds and ``interval`` the time between samples.
    Arrays are not compared by ``==``: signatures are compared by their distances.
    """

    file_id: int
    duration: float
    interval: float
    times: _F64
    phash: _U64
    dhash: _U64
    usable: NDArray[np.bool_]

    def __post_init__(self) -> None:
        count = len(self.times)
        columns = (self.times, self.phash, self.dhash, self.usable)
        if any(column.ndim != 1 or len(column) != count for column in columns):
            raise ValueError("a signature's columns are one-dimensional and of equal length")
        if not (math.isfinite(self.interval) and self.interval > 0):
            raise ValueError("the sample interval must be positive")
        if not (math.isfinite(self.duration) and self.duration >= 0):
            raise ValueError("the duration must be zero or more")
        if count > 1 and not bool(np.all(np.diff(self.times) > 0)):
            raise ValueError("sample times must be strictly increasing")

    def __len__(self) -> int:
        return len(self.times)

    @property
    def low_detail_share(self) -> float:
        """Share of the samples that are low detail (0 for a signature without samples)."""
        return float(1.0 - self.usable.mean()) if len(self) else 0.0

    def to_bytes(self) -> bytes:
        """The stored form; see the module docstring. Times are kept to the millisecond."""
        times = np.rint(self.times * 1000.0)
        if len(times) and (times.min() < 0 or times.max() > np.iinfo(np.uint32).max):
            raise ValueError("sample times must lie between 0 and 49 days")
        flags = np.where(self.usable, 0, _FLAG_LOW_DETAIL).astype(np.uint8)
        return b"".join(
            (
                _HEADER.pack(self.duration, self.interval, len(self)),
                times.astype(">u4").tobytes(),
                self.phash.astype(">u8").tobytes(),
                self.dhash.astype(">u8").tobytes(),
                flags.tobytes(),
            )
        )

    @classmethod
    def from_bytes(cls, file_id: int, value: bytes) -> VideoSignature:
        """Read a stored value. Raises ValueError when it is not one."""
        if len(value) < _HEADER.size:
            raise ValueError("a video signature is too short")
        duration, interval, count = _HEADER.unpack_from(value)
        if len(value) != _HEADER.size + count * _BYTES_PER_SAMPLE:
            raise ValueError(f"a video signature of {count} samples cannot be {len(value)} bytes")
        offset = _HEADER.size
        columns = []
        for dtype, size in ((">u4", 4), (">u8", 8), (">u8", 8), ("u1", 1)):
            columns.append(np.frombuffer(value, dtype=dtype, count=count, offset=offset))
            offset += size * count
        times, phash, dhash, flags = columns
        if np.any(flags & ~np.uint8(_FLAG_LOW_DETAIL)):
            raise ValueError("a video signature has unknown flags")
        return cls(
            file_id=file_id,
            duration=duration,
            interval=interval,
            times=times.astype(np.float64) / 1000.0,
            phash=phash.astype(np.uint64),
            dhash=dhash.astype(np.uint64),
            usable=(flags & _FLAG_LOW_DETAIL) == 0,
        )


def sample_interval(duration: float | None) -> float:
    """Seconds between samples for a video of ``duration`` seconds (see the module docstring).

    ``SAMPLE_INTERVAL`` up to ``MAX_SAMPLES`` samples, then the smallest whole multiple of it
    that keeps the count there. An unknown length gets ``SAMPLE_INTERVAL``.
    """
    if duration is None or not math.isfinite(duration) or duration <= 0:
        return SAMPLE_INTERVAL
    steps = max(1, math.ceil(duration / (SAMPLE_INTERVAL * MAX_SAMPLES)))
    return SAMPLE_INTERVAL * steps


def decoder_threads(workers: int) -> int:
    """Decoder threads for each of ``workers`` files decoded at once: the cores shared out."""
    cores = os.cpu_count() or 1
    return max(1, min(MAX_DECODER_THREADS, cores // max(1, workers)))


class _Samples:
    """Hashes of the frames as they arrive, thinned out past ``limit`` (see the docstring)."""

    def __init__(self, interval: float, limit: int) -> None:
        self.interval = interval
        self.limit = limit
        self.step = 1
        self.numbers: list[int] = []
        self.times: list[float] = []
        self.phash: list[int] = []
        self.dhash: list[int] = []
        self.usable: list[bool] = []

    def add(self, number: int, frame: ffmpeg.Frame) -> None:
        if number % self.step:
            return
        grid = np.frombuffer(frame.gray, dtype=np.uint8).astype(np.float64)
        grid = grid.reshape(FRAME_SIDE, FRAME_SIDE)
        self.numbers.append(number)
        self.times.append(frame.time)
        self.phash.append(int.from_bytes(phash_bits(grid), "big"))
        self.dhash.append(int.from_bytes(dhash_bits(grid), "big"))
        self.usable.append(float(grid.std()) >= LOW_DETAIL_STD)
        if len(self.numbers) > self.limit:
            self._thin()

    def _thin(self) -> None:
        self.step *= 2
        keep = [row for row, number in enumerate(self.numbers) if number % self.step == 0]
        self.numbers = [self.numbers[row] for row in keep]
        self.times = [self.times[row] for row in keep]
        self.phash = [self.phash[row] for row in keep]
        self.dhash = [self.dhash[row] for row in keep]
        self.usable = [self.usable[row] for row in keep]

    def signature(self, file_id: int, duration: float | None) -> VideoSignature:
        interval = self.interval * self.step
        if duration is None:
            duration = self.times[-1] + interval if self.times else 0.0
        return VideoSignature(
            file_id=file_id,
            duration=duration,
            interval=interval,
            times=np.rint(np.array(self.times, dtype=np.float64) * 1000.0) / 1000.0,
            phash=np.array(self.phash, dtype=np.uint64),
            dhash=np.array(self.dhash, dtype=np.uint64),
            usable=np.array(self.usable, dtype=np.bool_),
        )


def video_signature(
    path: Path,
    *,
    file_id: int = 0,
    cancelled: ffmpeg.Cancelled | None = None,
    threads: int | None = None,
) -> VideoSignature:
    """Probe ``path`` and compute its signature. Pure apart from running ffprobe and ffmpeg.

    Raises ``ReaderError`` as :func:`ffmpeg.probe` and :func:`ffmpeg.frames` do; a file
    without a video stream, or from which no picture can be decoded, is ``corrupt``. Times
    are rounded to the millisecond, as they are stored.
    """
    info = ffmpeg.probe(path, cancelled=cancelled)
    if info.video is None:
        raise ReaderError("the file has no video stream", kind="corrupt")
    duration = info.video.duration or info.duration
    interval = sample_interval(duration)
    frames = ffmpeg.frames(
        path,
        rate=1.0 / interval,
        width=FRAME_SIDE,
        height=FRAME_SIDE,
        timeout=ffmpeg.decode_timeout(duration),
        cancelled=cancelled,
        threads=threads,
    )
    samples = _Samples(interval, SAMPLE_LIMIT)
    for number, frame in enumerate(frames):
        samples.add(number, frame)
    if not samples.numbers:
        raise ReaderError("no picture could be decoded from the video", kind="corrupt")
    return samples.signature(file_id, duration)


# --------------------------------------------------------------------------- comparing


def nearest_samples(signature: VideoSignature, times: _F64) -> _Rows:
    """Row of ``signature``'s sample nearest to each of ``times``, or -1 when it is more than
    half an interval away (before the first sample or after the last). Ties go to the earlier.
    """
    query = np.asarray(times, dtype=np.float64)
    count = len(signature)
    if count == 0:
        return np.full(query.shape, -1, dtype=np.intp)
    own = signature.times
    after = np.searchsorted(own, query, side="left")  # own[after - 1] < query <= own[after]
    right = np.minimum(after, count - 1)
    left = np.maximum(after - 1, 0)
    to_left = np.abs(own[left] - query)
    to_right = np.abs(own[right] - query)
    rows = np.where(to_left <= to_right, left, right)
    close = np.minimum(to_left, to_right) <= signature.interval / 2
    found: _Rows = np.where(close, rows, -1).astype(np.intp)
    return found


def aligned_distances(
    a: VideoSignature, b: VideoSignature, offset: float = 0.0
) -> NDArray[np.int16]:
    """Hash distances of the usable samples of ``a`` to the samples of ``b`` at the same moment.

    For each usable sample of ``a`` at time ``t``, in order, the sample of ``b`` nearest to
    ``t + offset`` (:func:`nearest_samples`) is its partner. The result has shape
    ``(2, usable samples of a)``: pHash distances, then dHash distances. A sample is
    ``MISSING`` in both rows when it has no partner within half of ``b``'s interval, or when
    the partner is low detail: a black frame in one copy says nothing about the other.
    """
    if not math.isfinite(offset):
        raise ValueError("the offset must be a finite number of seconds")
    rows = np.flatnonzero(a.usable)
    partners = nearest_samples(b, a.times[rows] + offset)
    found = partners >= 0
    found[found] = b.usable[partners[found]]
    mine, theirs = rows[found], partners[found]
    distances = np.full((2, len(rows)), MISSING, dtype=np.int16)
    distances[0, found] = np.bitwise_count(a.phash[mine] ^ b.phash[theirs])
    distances[1, found] = np.bitwise_count(a.dhash[mine] ^ b.dhash[theirs])
    return distances


@dataclass(frozen=True, slots=True, eq=False)
class FrameIndex:
    """The usable samples of many videos in one array, for a ``match.index.HashIndex``.

    Entry ``n`` is sample ``samples[n]`` of ``signatures[videos[n]]``, taken at ``times[n]``
    with pHash ``hashes[n]``. ``ids`` are ``0 .. n - 1``: give them to the index with
    ``hashes``, and the ids it returns are positions in these arrays.
    """

    ids: NDArray[np.int64]
    hashes: _U64
    videos: _Rows
    samples: _Rows
    times: _F64 = field(repr=False)

    def __len__(self) -> int:
        return len(self.ids)


def frame_index(signatures: Sequence[VideoSignature]) -> FrameIndex:
    """Every usable sample of ``signatures``, with references back to video and row."""
    rows = [np.flatnonzero(signature.usable) for signature in signatures]
    counts = np.array([len(r) for r in rows], dtype=np.intp)
    total = int(counts.sum())
    if total == 0:
        empty = np.zeros(0, dtype=np.intp)
        return FrameIndex(np.zeros(0, np.int64), np.zeros(0, np.uint64), empty, empty, np.zeros(0))
    return FrameIndex(
        ids=np.arange(total, dtype=np.int64),
        hashes=np.concatenate([s.phash[r] for s, r in zip(signatures, rows, strict=True)]),
        videos=np.repeat(np.arange(len(signatures), dtype=np.intp), counts),
        samples=np.concatenate(rows).astype(np.intp),
        times=np.concatenate([s.times[r] for s, r in zip(signatures, rows, strict=True)]),
    )


# --------------------------------------------------------------------------- the library


@dataclass(slots=True)
class VideoFeatureSummary(FeatureSummary):
    """A :class:`FeatureSummary` with the videos skipped because ffmpeg is missing.

    ``unavailable`` videos are not issues: nothing is stored for them, so they are picked up
    once ffmpeg is installed. ``unavailable_reason`` says why, for people.
    """

    unavailable: int = 0
    unavailable_reason: str | None = None


def ensure_video_features(
    db: Database,
    job: JobContext,
    *,
    workers: int = 0,
    threads: int | None = None,
) -> VideoFeatureSummary:
    """Compute and store the signature of every present video that lacks a current one.

    Errors follow :func:`hashing.store.ensure_features`: a corrupt or unreadable video (or
    one that took too long) is stored as an error and not tried again until it changes; a
    locked or vanished file is reported and tried again next time; a file that changed is
    reported in ``changed``. A cancelled job keeps what was finished. Without ffmpeg nothing
    is decoded and every video waiting is counted as ``unavailable``.

    ``workers`` defaults to ``VIDEO_WORKERS`` and ``threads`` (each decoder's threads) to
    :func:`decoder_threads` of it.
    """
    repo = FeaturesRepo(db)

    def lacking() -> Iterator[FileRecord]:
        return repo.iter_lacking(FEATURE_FRAMES, VIDEO_VERSION, [MediaType.VIDEO])

    if not ffmpeg.available():
        return VideoFeatureSummary(
            unavailable=sum(1 for _ in lacking()), unavailable_reason=_tools_problem()
        )
    workers = workers or VIDEO_WORKERS
    decoder = threads or decoder_threads(workers)

    def records() -> Iterator[FileRecord]:
        for record in lacking():
            job.raise_if_cancelled()
            yield record

    def compute(record: FileRecord) -> Mapping[str, bytes]:
        signature = video_signature(
            record.path, file_id=record.id, cancelled=_cancel_check(job), threads=decoder
        )
        return {FEATURE_FRAMES: signature.to_bytes()}

    total = sum(1 for _ in lacking())
    with job.stage(STAGE_VIDEOS, total) as stage:
        summary = ensure_features(
            db, records(), compute, VERSIONS, job=job, stage=stage, workers=workers
        )
    return VideoFeatureSummary(
        computed=summary.computed,
        changed=summary.changed,
        issue_count=summary.issue_count,
        issues=summary.issues,
    )


def _cancel_check(job: JobContext) -> Callable[[], bool]:
    return lambda: job.cancelled


def _tools_problem() -> str:
    try:
        problem = ffmpeg.tools().problem
    except Exception as exc:  # noqa: BLE001 - only an explanation for people
        return str(exc) or "ffmpeg cannot be used"
    return problem or "ffmpeg cannot be used"


def load_video_signatures(db: Database, job: JobContext) -> list[VideoSignature]:
    """The current signatures of present videos of enabled roots, by file id.

    A stored value that cannot be read (which only a bug could cause) is logged and left
    out; the next :func:`ensure_video_features` does not replace it, so it stays visible.
    """
    repo = FeaturesRepo(db)
    signatures: list[VideoSignature] = []
    with job.stage(STAGE_LOAD) as stage:
        for file_id, value in repo.iter_values(FEATURE_FRAMES, VIDEO_VERSION, [MediaType.VIDEO]):
            try:
                signatures.append(VideoSignature.from_bytes(file_id, value))
            except ValueError as exc:
                log.warning("unreadable video signature of file %d: %s", file_id, exc)
            stage.advance()
            job.raise_if_cancelled()
    signatures.sort(key=lambda signature: signature.file_id)
    return signatures
