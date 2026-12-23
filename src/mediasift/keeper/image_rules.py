"""Keeper rules for pictures: the best-looking original beats its resized, re-encoded copies.

Most rules read the metadata already stored. Sharpness and exposure need the pixels: they are
computed once per file by :func:`ensure_quality_features` and cached as the features
``sharpness`` and ``exposure``, valid until the file changes. Call it for the members of the
groups before suggesting keepers; files without the features are simply not told apart by
those two rules.

Neither tells a picture from a copy that was scaled down and enlarged to its size again: at 512
pixels both look alike. For pictures of one size in a group of similar ones, a third feature
(``detail``) is therefore measured at full size, and only compared within the group: see
:func:`detail_shares`.

The weighted rules add up, so folder, name and date together could keep a lesser copy in a good
folder over the original in Downloads. The hard rule :class:`LesserCopyRule` stops that where
the facts are plain.

Every rule here gives the same score to all files that are not pictures, or whose value is
unknown, so the rules are harmless in groups of other media and of exact copies.
"""

from __future__ import annotations

import math
import struct
import threading
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from mediasift.core.errors import ReaderError
from mediasift.core.plugins import Reader
from mediasift.core.types import (
    RAW_EXTENSIONS,
    FileRecord,
    FileStatus,
    MatchKind,
    MediaMetadata,
    MediaType,
    RuleScore,
)
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.db.roots import RootsRepo
from mediasift.hashing.images import HDD_PICTURES
from mediasift.hashing.store import FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext
from mediasift.keeper.engine import Candidate, Rule
from mediasift.keeper.values import ValueRule, filled
from mediasift.readers.registry import reader_for as default_reader_for

FEATURE_SHARPNESS = "sharpness"
FEATURE_EXPOSURE = "exposure"
FEATURE_DETAIL = "detail"
QUALITY_VERSIONS: Mapping[str, int] = MappingProxyType({FEATURE_SHARPNESS: 2, FEATURE_EXPOSURE: 1})
DETAIL_VERSIONS: Mapping[str, int] = MappingProxyType({FEATURE_DETAIL: 1})
STAGE_QUALITY = "image quality"

# Every picture is measured at this size, so that a small copy, enlarged, shows as softer.
QUALITY_SIDE = 512
# Grey levels counted as clipped: blown highlights and blocked shadows.
_DARK, _LIGHT = 3, 252
# Sharpness is stated for a picture of this grey variance, so that brightness and contrast,
# which scale edges and variance alike, do not count as detail.
_REFERENCE_VARIANCE = 1000.0

# Differences up to these prove nothing to the hard rule: sharpness on its rule's log2 scale
# (smaller, darker, clipped and re-encoded copies measure up to half as much "sharper"), JPEG
# quality estimates, clipped percent (resizing and blurring alone move it by a few).
SHARPNESS_NOISE = 0.6
QUALITY_NOISE = 2.0
CLIPPED_NOISE = 4.0

ReaderFor = Callable[[Path], Reader | None]

_LOSSLESS_OR_CAMERA = frozenset({".heic", ".heif", ".hif", ".png", ".tif", ".tiff"})


# --------------------------------------------------------------------------- measuring


def measure(image: Image.Image) -> tuple[float, float]:
    """Sharpness (variance of the Laplacian, relative to contrast) and the clipped share.

    The picture is scaled to QUALITY_SIDE on its longer side first, up or down, so values
    of copies of different sizes compare.
    """
    width, height = image.size
    scale = QUALITY_SIDE / max(width, height, 1)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    grey = image.convert("L").resize(size, Image.Resampling.BILINEAR)
    pixels = np.asarray(grey, dtype=np.float64)
    if min(pixels.shape) < 3:
        return 0.0, 0.0
    centre = pixels[1:-1, 1:-1]
    laplacian = (
        pixels[:-2, 1:-1] + pixels[2:, 1:-1] + pixels[1:-1, :-2] + pixels[1:-1, 2:] - 4 * centre
    )
    clipped = np.count_nonzero((pixels <= _DARK) | (pixels >= _LIGHT)) / pixels.size
    sharpness = laplacian.var() * _REFERENCE_VARIANCE / (pixels.var() + 1.0)
    return float(sharpness), float(clipped)


# The picture is looked at in GRID x GRID cells, each by SAMPLES x SAMPLES of its 8x8 blocks,
# so a larger picture costs no more than its decoding.
_BLOCK = 8
_GRID = 8
_SAMPLES = 14
_LINES = 256
_LEVELS = (_GRID * _GRID, _BLOCK - 1)
# Levels are kept in quarters of a decibel above this one, one byte each.
_LOWEST_DB = -20.0
_STEPS_PER_DB = 4
# Decoding needs up to about 9 bytes a pixel. Larger pictures are not measured, and no more
# than this many pixels are decoded at the same time.
MAX_DETAIL_PIXELS = 120_000_000


def _cosines() -> NDArray[np.float32]:
    """The matrix of the 8-point DCT that JPEG uses."""
    place, wave = np.meshgrid(np.arange(_BLOCK), np.arange(_BLOCK))
    matrix = 0.5 * np.cos((2 * place + 1) * wave * np.pi / (2 * _BLOCK))
    matrix[0] /= math.sqrt(2)
    return matrix.astype(np.float32)


_DCT = _cosines()


def measure_detail(image: Image.Image) -> bytes:
    """How strong the coarse to the finest detail is in each part of a full-size picture.

    Per cell of the grid, the mean square of the DCT coefficients of waves 1 to 7, over rows
    and columns, on JPEG's own 8x8 blocks: there, what a JPEG has thrown away is zero and its
    block edges do not count as detail. The last four bytes say how far lines of the picture
    repeat their neighbours (:func:`_repetition`). Empty for a picture too small to say.
    """
    grey = np.asarray(image.convert("L"))
    if min(grey.shape) < _GRID * _BLOCK:
        return b""
    power = _wave_power(grey[np.ix_(_sampled(grey.shape[0]), _sampled(grey.shape[1]))])
    steps = np.rint((10 * np.log10(power + 0.01) - _LOWEST_DB) * _STEPS_PER_DB)
    stored: bytes = np.clip(steps, 0, 255).astype(np.uint8).tobytes()
    return stored + struct.pack("<f", max(_repetition(grey), _repetition(grey.T)))


def _sampled(side: int) -> NDArray[np.intp]:
    """The rows (or columns) of the blocks looked at: _SAMPLES blocks of each cell in turn."""
    edges = np.arange(_GRID + 1) * (side // _BLOCK) // _GRID
    spread = np.linspace(0, 1, _SAMPLES)
    blocks = edges[:-1, None] + spread * (np.diff(edges)[:, None] - 1)
    starts = blocks.astype(np.intp).ravel() * _BLOCK
    rows: NDArray[np.intp] = (starts[:, None] + np.arange(_BLOCK)).ravel()
    return rows


def _wave_power(pixels: NDArray[np.uint8]) -> NDArray[np.float32]:
    """Mean square of waves 1 to 7 per cell, over rows and columns alike."""
    side = _GRID * _SAMPLES
    across = pixels.astype(np.float32).reshape(side, _BLOCK, side, _BLOCK) @ _DCT.T
    power = np.square(across.swapaxes(1, 3) @ _DCT.T)
    cells = power.reshape(_GRID, _SAMPLES, _BLOCK, _GRID, _SAMPLES, _BLOCK).mean(axis=(1, 4))
    waves = (cells.sum(axis=3).swapaxes(1, 2) + cells.sum(axis=1)) / 2
    found: NDArray[np.float32] = waves[:, :, 1:].reshape(_LEVELS)
    return found


def _repetition(grey: NDArray[np.uint8]) -> float:
    """How much smaller the smallest steps between neighbouring columns are than most: 0..1.

    Enlarging without smoothing repeats columns, so some steps are next to nothing.
    """
    rows = np.linspace(0, grey.shape[0] - 1, _LINES).astype(np.intp)
    steps = np.abs(np.diff(grey[rows].astype(np.float32), axis=1))
    # Capped, so that a few hard edges do not decide.
    strength = np.square(np.minimum(steps, 16)).mean(axis=0)
    runs = np.sort(strength[: len(strength) // 16 * 16].reshape(-1, 16), axis=1)
    return float(np.median((runs[:, 1] + 0.05) / (runs[:, 11] + 0.05)))


@dataclass(frozen=True, slots=True)
class _Detail:
    """What :func:`measure_detail` found: level in decibel per cell and wave (1 to 7)."""

    levels: NDArray[np.float64]
    repetition: float


def _decoded(value: bytes) -> _Detail:
    count = _LEVELS[0] * _LEVELS[1]
    steps = np.frombuffer(value, dtype=np.uint8, count=count).reshape(_LEVELS)
    levels = steps / _STEPS_PER_DB + _LOWEST_DB
    return _Detail(levels, struct.unpack("<f", value[count:])[0])


def encode(value: float) -> bytes:
    return struct.pack("<d", value)


def decode(value: bytes | None) -> float | None:
    if value is None or len(value) != 8:
        return None
    found: float = struct.unpack("<d", value)[0]
    return found if math.isfinite(found) else None


def ensure_quality_features(
    db: Database,
    job: JobContext,
    file_ids: Iterable[int],
    reader_for: ReaderFor = default_reader_for,
    *,
    workers: int = 0,
) -> FeatureSummary:
    """Compute and cache sharpness and exposure of the pictures among these files.

    Pictures whose size alone does not tell them from another one of their group are then
    measured once more at full size (``detail``). Only present pictures of enabled folders that
    lack a valid value are read.
    """
    asked = dict.fromkeys(file_ids)
    enabled = {root.id for root in RootsRepo(db).list(enabled_only=True)}
    records = {
        file_id: record
        for file_id, record in FilesRepo(db).get_many(asked).items()
        if record.media_type is MediaType.IMAGE
        and record.status is FileStatus.PRESENT
        and record.root_id in enabled
    }

    def load(record: FileRecord, max_side: int) -> Image.Image:
        reader = reader_for(record.path)
        if reader is None or not reader.available():
            raise ReaderError(f"no reader for {record.path.suffix}", "unavailable")
        return reader.load_image(record.path, max_side)

    def small(record: FileRecord) -> dict[str, bytes]:
        sharpness, exposure = measure(load(record, QUALITY_SIDE))
        return {FEATURE_SHARPNESS: encode(sharpness), FEATURE_EXPOSURE: encode(exposure)}

    summary = _ensure(db, job, records.values(), small, QUALITY_VERSIONS, workers)
    readable = _known(db, records, QUALITY_VERSIONS)
    sizes = _unsettled(db, asked, {i: r for i, r in records.items() if i in readable})
    budget = _PixelBudget(MAX_DETAIL_PIXELS)

    def full(record: FileRecord) -> dict[str, bytes]:
        width, height = sizes[record.id]
        with budget.take(width * height):
            return {FEATURE_DETAIL: measure_detail(load(record, max(width, height)))}

    chosen = [records[file_id] for file_id in sizes]
    _add(summary, _ensure(db, job, chosen, full, DETAIL_VERSIONS, workers))
    return summary


def _known(db: Database, ids: Iterable[int], versions: Mapping[str, int]) -> set[int]:
    """The files that have a valid value of every one of these features."""
    features, ids = FeaturesRepo(db), list(ids)
    found = [set(features.get_many(ids, name, version)) for name, version in versions.items()]
    return set.intersection(*found)


def _ensure(
    db: Database,
    job: JobContext,
    records: Iterable[FileRecord],
    compute: Callable[[FileRecord], Mapping[str, bytes]],
    versions: Mapping[str, int],
    workers: int,
) -> FeatureSummary:
    records = list(records)
    known = _known(db, [record.id for record in records], versions)
    lacking = [record for record in records if record.id not in known]
    with job.stage(STAGE_QUALITY, len(lacking)) as stage:
        if not lacking:
            return FeatureSummary()
        return ensure_features(
            db,
            lacking,
            compute,
            versions,
            job=job,
            stage=stage,
            workers=workers,
            hdd_workers=HDD_PICTURES,
        )


def _add(summary: FeatureSummary, other: FeatureSummary) -> None:
    summary.computed += other.computed
    summary.changed |= other.changed
    summary.issue_count += other.issue_count - len(other.issues)
    for issue in other.issues:
        summary.add_issue(issue)


def _unsettled(
    db: Database, asked: Collection[int], records: Mapping[int, FileRecord]
) -> dict[int, tuple[int, int]]:
    """Pictures of similar-picture groups to measure at full size, with their pixel sizes.

    Only groups asked for as a whole count: the frames of a burst may lie in such groups too,
    but how they are ranked does not need it.
    """
    found: dict[int, tuple[int, int]] = {}
    metadata = {
        file_id: meta
        for file_id, meta in MetadataRepo(db).get_many(records).items()
        if records[file_id].path.suffix.lower() not in RAW_EXTENSIONS
    }
    for group in MatchesRepo(db).iter_groups(MatchKind.SIMILAR_IMAGE):
        if not all(member.file_id in asked for member in group.members):
            continue
        by_size: dict[tuple[int, int], list[int]] = defaultdict(list)
        for member in group.members:
            meta = metadata.get(member.file_id)
            if meta is not None and meta.width and meta.height:
                by_size[meta.width, meta.height].append(member.file_id)
        for size, ids in by_size.items():
            if size[0] * size[1] > MAX_DETAIL_PIXELS:
                continue
            for one in ids:
                for other in ids:
                    if one != other and _could_testify(metadata[one], metadata[other]):
                        found[one] = found[other] = size
    return found


class _PixelBudget:
    """Limits how many pixels the workers decode at the same time, and so the memory."""

    def __init__(self, limit: int) -> None:
        self._limit = self._free = limit
        self._changed = threading.Condition()

    @contextmanager
    def take(self, pixels: int) -> Iterator[None]:
        pixels = min(pixels, self._limit)
        with self._changed:
            self._changed.wait_for(lambda: self._free >= pixels)
            self._free -= pixels
        try:
            yield
        finally:
            with self._changed:
                self._free += pixels
                self._changed.notify_all()


# --------------------------------------------------------------------------- rules


def _pixels(candidate: Candidate) -> tuple[int, int] | None:
    meta = candidate.metadata
    if candidate.record.media_type is not MediaType.IMAGE or meta is None:
        return None
    if not meta.width or not meta.height or meta.width < 1 or meta.height < 1:
        return None
    return meta.width, meta.height


def _is_jpeg(candidate: Candidate) -> bool:
    meta = candidate.metadata
    return meta is not None and (meta.codec or "").upper() in {"JPEG", "MPO"}


# --------------------------------------------------------------------------- detail in a group

# WebP redraws fine detail and leaves marks of its own that measure like it: such a file says
# nothing about the detail of another.
_FAITHFUL_CODECS = frozenset({"JPEG", "MPO", "HEIF", "PNG", "TIFF", "BMP"})
# Below this level (decibel) there is only rounding noise.
_FLOOR_DB = -4.0
# So much stronger (decibel) must the fine detail of the other picture be, in so many cells and
# in this share of the cells where it has any (at this level or stronger) ...
_LEAD_DB = 9.0
_LEAD_CELLS = 8
_LEAD_SHARE = 0.4
_REAL_DB = 6.0
# ... with a lead of this much in every wave: hard JPEG compression takes away single waves.
_LEAD_EACH_DB = 4.0
# ... whose coarse detail is the same within this: elsewhere, something was written over it.
_SAME_DB = 2.0
_WITNESSES = 10
# The finest detail starts at one of these waves (of 1 to 7).
_CUTS = (3, 4, 5, 6)
DETAIL_REASON = "more real detail at the same size"
# Repeated lines: an absolute limit, and one relative to the other picture. The first pair is
# proof of an enlargement, the second enough not to trust the picture about another one.
_REPEATED = (0.25, 0.6)
_DOUBTFUL = (0.5, 0.8)


@dataclass(frozen=True, slots=True)
class _Exhibit:
    """What :func:`detail_shares` knows of a picture: its size, what was measured, whether its
    detail is its own (``_FAITHFUL_CODECS``), and the camera facts it has."""

    size: tuple[int, int]
    detail: bytes
    faithful: bool
    facts: frozenset[str]

    def can_testify(self, other: frozenset[str]) -> bool:
        """Whether this picture could show that one of the same size with the ``other`` facts
        lacks detail. One with camera facts that the witness has lost is not made from it."""
        return self.faithful and not other > self.facts


def _could_testify(witness: MediaMetadata, other: MediaMetadata) -> bool:
    """``_Exhibit.can_testify`` before anything was measured."""
    size = (witness.width or 0, witness.height or 0)
    exhibit = _Exhibit(size, b"", _is_faithful(witness), _all_facts(witness))
    return exhibit.can_testify(_all_facts(other))


def _is_faithful(meta: MediaMetadata) -> bool:
    return (meta.codec or "").upper() in _FAITHFUL_CODECS


def detail_shares(group: Sequence[Candidate]) -> list[float]:
    """The share of its width that each picture really has detail for: 1.0 unless proved less.

    A picture enlarged from a small one has its pixels, but no fine detail. Real pictures are
    often soft too, so nothing is concluded from one picture alone: only another one of the
    group with the same number of pixels, and clearly finer detail all over the scene, shows
    that this one was enlarged (or blurred, or pressed hard).

    A picture *larger* than all others cannot be judged: a soft original beside a small copy
    looks the same as an enlargement of that copy.
    """
    return list(_shares(tuple(_exhibit(candidate) for candidate in group)))


def _exhibit(candidate: Candidate) -> _Exhibit | None:
    size, detail = _pixels(candidate), candidate.features.get(FEATURE_DETAIL)
    meta = candidate.metadata
    if size is None or meta is None or _is_raw(candidate) or detail is None:
        return None
    if len(detail) != _LEVELS[0] * _LEVELS[1] + 4:
        return None  # empty for a picture too small to say, or damaged
    return _Exhibit(size, detail, _is_faithful(meta), _all_facts(meta))


_PAIRS_AT_ONCE = 512


@lru_cache(maxsize=16)  # two rules ask about each group, one after the other
def _shares(group: tuple[_Exhibit | None, ...]) -> tuple[float, ...]:
    shares = [1.0] * len(group)
    by_size: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, exhibit in enumerate(group):
        if exhibit is not None:
            by_size[exhibit.size].append(i)
    for alike in by_size.values():
        if len(alike) < 2:
            continue
        exhibits = {i: exhibit for i in alike if (exhibit := group[i]) is not None}
        details = {i: _decoded(exhibit.detail) for i, exhibit in exhibits.items()}
        # The most detailed ones say it all; asking all would take long in a very large group.
        witnesses = sorted(alike, key=lambda i: -float(details[i].levels[:, 2:].mean()))
        pairs = [
            (i, j)
            for i in alike
            for j in witnesses[:_WITNESSES]
            if i != j and exhibits[j].can_testify(exhibits[i].facts)
        ]
        for start in range(0, len(pairs), _PAIRS_AT_ONCE):
            some = pairs[start : start + _PAIRS_AT_ONCE]
            found = _shares_beside([details[i] for i, _ in some], [details[j] for _, j in some])
            for (i, _), share in zip(some, found, strict=True):
                shares[i] = min(shares[i], share)
    return tuple(shares)


def _shares_beside(ones: Sequence[_Detail], witnesses: Sequence[_Detail]) -> list[float]:
    """The share of each picture beside its witness; all in one go, as there are many."""
    mine = np.maximum(np.stack([one.levels for one in ones]), _FLOOR_DB)
    theirs = np.maximum(np.stack([witness.levels for witness in witnesses]), _FLOOR_DB)
    lead = theirs - mine  # (pairs, cells, waves)
    coarse = lead[:, :, :2].mean(axis=2)
    # A picture with more contrast is ahead everywhere: that is not detail.
    strongest = np.argsort(-theirs[:, :, 0], axis=1, kind="stable")[:, :_LEAD_CELLS]
    contrast = np.median(np.take_along_axis(coarse, strongest, axis=1), axis=1)[:, None]
    same = np.abs(coarse - contrast) <= _SAME_DB
    shares = np.ones(len(ones))
    for cut in reversed(_CUTS):  # the lowest that shows it counts
        real = same & (theirs[:, :, cut - 1 :].mean(axis=2) >= _REAL_DB)
        fine = lead[:, :, cut - 1 :] - np.maximum(contrast, 0.0)[:, :, None]
        ahead = real & (fine.mean(axis=2) >= _LEAD_DB) & (fine.min(axis=2) >= _LEAD_EACH_DB)
        enough = np.maximum(_LEAD_CELLS, _LEAD_SHARE * np.count_nonzero(real, axis=1))
        shares[np.count_nonzero(ahead, axis=1) >= enough] = cut / _BLOCK
    return [
        1.0
        if _repeats(witness, one, _DOUBTFUL)
        # Enlarged without smoothing; from which size does not show.
        else 0.5
        if _repeats(one, witness, _REPEATED)
        else float(share)
        for one, witness, share in zip(ones, witnesses, shares, strict=True)
    ]


def _real_pixels(log_pixels: float, share: float) -> float:
    """The number of pixels (log2) that would hold the detail a picture has."""
    return round(log_pixels + 2 * math.log2(share), 1)


def _repeats(one: _Detail, beside: _Detail, limits: tuple[float, float]) -> bool:
    return one.repetition < min(limits[0], limits[1] * beside.repetition)


class ResolutionRule(ValueRule):
    """More pixels: the full-size original beats resized copies.

    Compared on a log scale rounded to a tenth of a doubling, so a crop of a few pixels
    does not count. Pixels count only as far as there is detail for them
    (:func:`detail_shares`). ``detail`` False is for groups of different shots, whose detail
    does not compare.
    """

    name = "resolution"

    def __init__(self, *, detail: bool = True) -> None:
        self.features = DETAIL_VERSIONS if detail else MappingProxyType({})

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        own = [self.value(candidate) for candidate in group]
        shares = detail_shares(group)
        real = [
            None if value is None else _real_pixels(value, share)
            for value, share in zip(own, shares, strict=True)
        ]
        # Where all have the same number of pixels, only the detail can set one apart.
        same_size = min(shares) < 1 and len({value for value in own if value is not None}) == 1
        scores = []
        for candidate, value, share, score in zip(group, own, shares, filled(real), strict=True):
            reason = "" if value is None or share < 1 else self.reason(candidate, value)
            scores.append(RuleScore(score, DETAIL_REASON if reason and same_size else reason))
        return scores

    def value(self, candidate: Candidate) -> float | None:
        size = _pixels(candidate)
        return None if size is None else round(math.log2(size[0] * size[1]), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        size = _pixels(candidate)
        assert size is not None
        return f"higher resolution ({size[0]}×{size[1]})"


class JpegQualityRule(ValueRule):
    """A JPEG saved at higher quality is likelier the original than a recompressed copy."""

    name = "jpeg_quality"

    def value(self, candidate: Candidate) -> float | None:
        meta = candidate.metadata
        if not _is_jpeg(candidate) or meta is None:
            return None
        quality = meta.extra.get("jpeg_quality_estimate")
        if isinstance(quality, bool) or not isinstance(quality, int | float):
            return None
        return float(quality)

    def reason(self, candidate: Candidate, value: float) -> str:
        return f"less compressed (JPEG quality about {round(value)})"


class BytesPerPixelRule(ValueRule):
    """Among JPEGs, more bytes per pixel means more detail kept: a weak hint of the original."""

    name = "bytes_per_pixel"

    def value(self, candidate: Candidate) -> float | None:
        size = _pixels(candidate)
        bytes_ = candidate.record.signature.size
        if size is None or not _is_jpeg(candidate) or bytes_ <= 0:
            return None
        return round(math.log2(bytes_ / (size[0] * size[1])), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        return "more detail stored per pixel"


class SharpnessRule(ValueRule):
    """A sharper picture (no blur, not enlarged from a small copy) is kept first."""

    name = "sharpness"
    features = MappingProxyType({FEATURE_SHARPNESS: QUALITY_VERSIONS[FEATURE_SHARPNESS]})

    def value(self, candidate: Candidate) -> float | None:
        found = decode(candidate.features.get(FEATURE_SHARPNESS))
        # Log scale, rounded: small differences are noise of the encoder.
        return None if found is None else round(math.log2(1.0 + found), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        return "sharper"


class ExposureRule(ValueRule):
    """Fewer blown highlights and blocked shadows, counted in whole percent."""

    name = "exposure"
    features = MappingProxyType({FEATURE_EXPOSURE: QUALITY_VERSIONS[FEATURE_EXPOSURE]})

    def value(self, candidate: Candidate) -> float | None:
        found = decode(candidate.features.get(FEATURE_EXPOSURE))
        return None if found is None else -round(found * 100)

    def reason(self, candidate: Candidate, value: float) -> str:
        return "better exposed (less clipped)"


class MetadataRule(ValueRule):
    """Copies made by chat apps and editors lose the camera's facts: keep the complete one."""

    name = "metadata"

    def value(self, candidate: Candidate) -> float | None:
        meta = candidate.metadata
        if candidate.record.media_type is not MediaType.IMAGE or meta is None:
            return None
        return float(len(_all_facts(meta)))

    def reason(self, candidate: Candidate, value: float) -> str:
        facts = _facts(candidate.metadata)
        return f"more complete metadata ({', '.join(facts)})" if facts else "has EXIF"


def _is_raw(candidate: Candidate) -> bool:
    return candidate.record.path.suffix.lower() in RAW_EXTENSIONS


def _facts(meta: MediaMetadata | None) -> list[str]:
    if meta is None:
        return []
    facts = {
        "date": meta.taken_at is not None,
        "camera": bool(meta.camera_make or meta.camera_model),
        "location": meta.gps_lat is not None and meta.gps_lon is not None,
    }
    return [name for name, present in facts.items() if present]


def _all_facts(meta: MediaMetadata) -> frozenset[str]:
    return frozenset(_facts(meta) + (["exif"] if meta.extra.get("has_exif") else []))


class FormatRule(ValueRule):
    """Camera raw, HEIC, PNG and TIFF are more often originals than WebP or JPEG re-encodes.

    Only a weak hint: a PNG may as well be a screenshot.
    """

    name = "format"

    def value(self, candidate: Candidate) -> float | None:
        if candidate.record.media_type is not MediaType.IMAGE:
            return None
        ext = candidate.record.path.suffix.lower()
        return 2.0 if ext in RAW_EXTENSIONS else 1.0 if ext in _LOSSLESS_OR_CAMERA else 0.0

    def reason(self, candidate: Candidate, value: float) -> str:
        ext = candidate.record.path.suffix.lstrip(".").upper()
        return f"{ext} is more likely the original format"


# --------------------------------------------------------------------------- the lesser copy


MAX_LESSER_REASONS = 2


@dataclass(frozen=True, slots=True)
class _Picture:
    """What is known about one picture, as the rules above count it."""

    pixels: float
    detail_share: float
    sharpness: float
    exposure: float
    quality: float | None
    facts: frozenset[str]
    raw: bool

    @property
    def real_pixels(self) -> float:
        return _real_pixels(self.pixels, self.detail_share)


def _picture(candidate: Candidate, detail_share: float) -> _Picture | None:
    """None when the size or a measured value is unknown: such a file is not compared."""
    pixels = ResolutionRule().value(candidate)
    sharpness = SharpnessRule().value(candidate)
    exposure = ExposureRule().value(candidate)
    meta = candidate.metadata
    if meta is None or pixels is None or sharpness is None or exposure is None:
        return None
    return _Picture(
        pixels,
        detail_share,
        sharpness,
        exposure,
        JpegQualityRule().value(candidate),
        _all_facts(meta),
        _is_raw(candidate),
    )


def _quality_lead(one: _Picture, copy: _Picture) -> float:
    """How much higher the JPEG quality of ``one`` is, where that number means something.

    A re-save writes whatever quality it likes. So the number of a file that was scaled to
    another size, or that lost all the camera's facts beside one that has them, is no evidence.
    """
    if one.quality is None or copy.quality is None or one.pixels != copy.pixels:
        return 0.0
    if one.facts - {"exif"} and not copy.facts - {"exif"}:
        return 0.0
    return one.quality - copy.quality


def _more_detail(one: _Picture, copy: _Picture) -> bool:
    """Both have the same pixels, but those of ``copy`` were filled in or washed out."""
    return one.pixels == copy.pixels and copy.detail_share < one.detail_share == 1


def _beats(one: _Picture, copy: _Picture) -> bool:
    """``one`` is nowhere worse than ``copy`` and somewhere clearly better."""
    if copy.raw or not copy.facts <= one.facts:
        return False
    detail = _more_detail(one, copy)
    # What an enlarged copy was sharpened to and saved at does not bring its detail back.
    quality = 0.0 if detail else _quality_lead(one, copy)
    # Clipping takes contrast away and leaves hard edges, so a clearly more clipped picture
    # measures "sharper" than it is: its sharpness is then no evidence.
    clipped = one.exposure > copy.exposure + CLIPPED_NOISE
    softer = one.sharpness < copy.sharpness - SHARPNESS_NOISE and not clipped and not detail
    worse = (
        one.real_pixels < copy.real_pixels
        or softer
        or one.exposure < copy.exposure - CLIPPED_NOISE
        or quality < -QUALITY_NOISE
    )
    better = (
        one.real_pixels > copy.real_pixels
        or one.sharpness > copy.sharpness + SHARPNESS_NOISE
        or one.exposure > copy.exposure + CLIPPED_NOISE
        or quality > QUALITY_NOISE
        or one.facts > copy.facts
        # A raw file holds everything a JPEG of the same shot holds, and more.
        or one.raw
    )
    return better and not worse


def _better_in(candidate: Candidate, one: _Picture, beaten: Sequence[_Picture]) -> list[str]:
    """What ``candidate`` is better in than pictures it beats, the most telling first.

    Each is worded as the weighted rule for it words it, so that the engine says it once.
    """
    aspects: tuple[tuple[ValueRule | None, Callable[[_Picture], bool]], ...] = (
        (ResolutionRule(), lambda copy: one.pixels > copy.pixels),
        (None, lambda copy: _more_detail(one, copy)),
        (FormatRule(), lambda copy: one.raw and not copy.raw),
        (MetadataRule(), lambda copy: one.facts > copy.facts),
        (SharpnessRule(), lambda copy: one.sharpness > copy.sharpness + SHARPNESS_NOISE),
        (ExposureRule(), lambda copy: one.exposure > copy.exposure + CLIPPED_NOISE),
        (JpegQualityRule(), lambda copy: _quality_lead(one, copy) > QUALITY_NOISE),
    )
    found = []
    for rule, better in aspects:
        if not any(better(copy) for copy in beaten):
            continue
        if rule is None:
            found.append(DETAIL_REASON)
        elif (value := rule.value(candidate)) is not None:
            found.append(rule.reason(candidate, value))
    return found


class LesserCopyRule(Rule):
    """A picture that another one beats is never kept over it, wherever it lies (a hard rule).

    "Beats" means at least as good in everything known about the picture itself (pixels,
    detail, clipping, JPEG quality, camera facts) and clearly better in one. A file that is
    better in one thing and worse in another is left to the weighted rules. A camera raw file
    is never the lesser one, and beats a JPEG that is no better than it in anything.

    The reason says what the file is better in than those it beats: the two most telling things.
    """

    name = "lesser_copy"
    about_others = True

    def __init__(self, *, detail: bool = True) -> None:
        """``detail`` False as for :class:`ResolutionRule`."""
        self.features = {**QUALITY_VERSIONS, **(DETAIL_VERSIONS if detail else {})}

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        return self.score_group(group)[list(group).index(candidate)]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        shares = detail_shares(group)
        pictures = [_picture(c, share) for c, share in zip(group, shares, strict=True)]
        known = [picture for picture in pictures if picture is not None]
        scores = []
        for candidate, picture in zip(group, pictures, strict=True):
            if picture is None:
                scores.append(RuleScore(1.0))
                continue
            if any(_beats(other, picture) for other in known):
                scores.append(RuleScore(0.0))
                continue
            beaten = [other for other in known if _beats(picture, other)]
            better = _better_in(candidate, picture, beaten)
            scores.append(RuleScore(1.0, ", ".join(better[:MAX_LESSER_REASONS])))
        return scores
