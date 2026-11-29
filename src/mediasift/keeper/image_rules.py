"""Keeper rules for pictures: the best-looking original beats its resized, re-encoded copies.

Most rules read the metadata already stored. Sharpness and exposure need the pixels: they are
computed once per file by :func:`ensure_quality_features` and cached as the features
``sharpness`` and ``exposure``, valid until the file changes. Call it for the members of the
groups before suggesting keepers; files without the features are simply not told apart by
those two rules.

Every rule here gives the same score to all files that are not pictures, or whose value is
unknown, so the rules are harmless in groups of other media and of exact copies.
"""

from __future__ import annotations

import math
import struct
from abc import abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

import numpy as np
from PIL import Image

from mediasift.core.errors import ReaderError
from mediasift.core.plugins import Reader
from mediasift.core.types import FileRecord, FileStatus, MediaType, RuleScore
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.roots import RootsRepo
from mediasift.hashing.store import FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext
from mediasift.keeper.engine import Candidate, Rule
from mediasift.readers.registry import reader_for as default_reader_for

FEATURE_SHARPNESS = "sharpness"
FEATURE_EXPOSURE = "exposure"
QUALITY_VERSIONS: Mapping[str, int] = MappingProxyType({FEATURE_SHARPNESS: 1, FEATURE_EXPOSURE: 1})
STAGE_QUALITY = "image quality"

# Every picture is measured at this size, so that a small copy, enlarged, shows as softer.
QUALITY_SIDE = 512
# Grey levels counted as clipped: blown highlights and blocked shadows.
_DARK, _LIGHT = 3, 252

ReaderFor = Callable[[Path], Reader | None]

_RAW = frozenset({".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".pef", ".srw"})
_LOSSLESS_OR_CAMERA = frozenset({".heic", ".heif", ".hif", ".png", ".tif", ".tiff"})


# --------------------------------------------------------------------------- measuring


def measure(image: Image.Image) -> tuple[float, float]:
    """Sharpness (variance of the Laplacian) and the clipped share of a picture.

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
    return float(laplacian.var()), float(clipped)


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

    Only present pictures of enabled folders that lack a valid value are read.
    """
    enabled = {root.id for root in RootsRepo(db).list(enabled_only=True)}
    records = [
        record
        for record in FilesRepo(db).get_many(dict.fromkeys(file_ids)).values()
        if record.media_type is MediaType.IMAGE
        and record.status is FileStatus.PRESENT
        and record.root_id in enabled
    ]
    features = FeaturesRepo(db)
    ids = [record.id for record in records]
    known = [
        set(features.get_many(ids, name, version)) for name, version in QUALITY_VERSIONS.items()
    ]
    lacking = [record for record in records if not all(record.id in k for k in known)]

    def compute(record: FileRecord) -> dict[str, bytes]:
        reader = reader_for(record.path)
        if reader is None or not reader.available():
            raise ReaderError(f"no reader for {record.path.suffix}", "unavailable")
        sharpness, exposure = measure(reader.load_image(record.path, QUALITY_SIDE))
        return {FEATURE_SHARPNESS: encode(sharpness), FEATURE_EXPOSURE: encode(exposure)}

    with job.stage(STAGE_QUALITY, len(lacking)) as stage:
        if not lacking:
            return FeatureSummary()
        return ensure_features(
            db, lacking, compute, QUALITY_VERSIONS, job=job, stage=stage, workers=workers
        )


# --------------------------------------------------------------------------- rules


def _filled(values: Sequence[float | None]) -> list[float]:
    """Unknown values become the mean of the known ones: no opinion, neither good nor bad."""
    known = [value for value in values if value is not None]
    neutral = math.fsum(known) / len(known) if known else 0.0
    return [neutral if value is None else value for value in values]


class _ValueRule(Rule):
    """A rule over one optional number per candidate; unknown values are neutral."""

    @abstractmethod
    def value(self, candidate: Candidate) -> float | None:
        """The candidate's number, or None when it is unknown."""

    @abstractmethod
    def reason(self, candidate: Candidate, value: float) -> str:
        """What the value says in favour of the candidate, in plain words."""

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        return self.score_group([candidate])[0]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        raw = [self.value(c) for c in group]
        filled = _filled(raw)
        return [
            RuleScore(value, "" if known is None else self.reason(c, value))
            for c, known, value in zip(group, raw, filled, strict=True)
        ]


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


class ResolutionRule(_ValueRule):
    """More pixels: the full-size original beats resized copies.

    Compared on a log scale rounded to a tenth of a doubling, so a crop of a few pixels
    does not count.
    """

    name = "resolution"

    def value(self, candidate: Candidate) -> float | None:
        size = _pixels(candidate)
        return None if size is None else round(math.log2(size[0] * size[1]), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        size = _pixels(candidate)
        assert size is not None
        return f"higher resolution ({size[0]}×{size[1]})"


class JpegQualityRule(_ValueRule):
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


class BytesPerPixelRule(_ValueRule):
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


class SharpnessRule(_ValueRule):
    """A sharper picture (no blur, not enlarged from a small copy) is kept first."""

    name = "sharpness"
    features = MappingProxyType({FEATURE_SHARPNESS: QUALITY_VERSIONS[FEATURE_SHARPNESS]})

    def value(self, candidate: Candidate) -> float | None:
        found = decode(candidate.features.get(FEATURE_SHARPNESS))
        # Log scale, rounded: small differences are noise of the encoder.
        return None if found is None else round(math.log2(1.0 + found), 1)

    def reason(self, candidate: Candidate, value: float) -> str:
        return "sharper"


class ExposureRule(_ValueRule):
    """Fewer blown highlights and blocked shadows, counted in whole percent."""

    name = "exposure"
    features = MappingProxyType({FEATURE_EXPOSURE: QUALITY_VERSIONS[FEATURE_EXPOSURE]})

    def value(self, candidate: Candidate) -> float | None:
        found = decode(candidate.features.get(FEATURE_EXPOSURE))
        return None if found is None else -round(found * 100)

    def reason(self, candidate: Candidate, value: float) -> str:
        return "better exposed (less clipped)"


class MetadataRule(_ValueRule):
    """Copies made by chat apps and editors lose the camera's facts: keep the complete one."""

    name = "metadata"

    def value(self, candidate: Candidate) -> float | None:
        meta = candidate.metadata
        if candidate.record.media_type is not MediaType.IMAGE or meta is None:
            return None
        return float(len(_facts(candidate)) + bool(meta.extra.get("has_exif")))

    def reason(self, candidate: Candidate, value: float) -> str:
        facts = _facts(candidate)
        return f"more complete metadata ({', '.join(facts)})" if facts else "has EXIF"


def _facts(candidate: Candidate) -> list[str]:
    meta = candidate.metadata
    if meta is None:
        return []
    facts = {
        "date": meta.taken_at is not None,
        "camera": bool(meta.camera_make or meta.camera_model),
        "location": meta.gps_lat is not None and meta.gps_lon is not None,
    }
    return [name for name, present in facts.items() if present]


class FormatRule(_ValueRule):
    """Camera raw, HEIC, PNG and TIFF are more often originals than WebP or JPEG re-encodes.

    Only a weak hint: a PNG may as well be a screenshot.
    """

    name = "format"

    def value(self, candidate: Candidate) -> float | None:
        if candidate.record.media_type is not MediaType.IMAGE:
            return None
        ext = candidate.record.path.suffix.lower()
        return 2.0 if ext in _RAW else 1.0 if ext in _LOSSLESS_OR_CAMERA else 0.0

    def reason(self, candidate: Candidate, value: float) -> str:
        ext = candidate.record.path.suffix.lstrip(".").upper()
        return f"{ext} is more likely the original format"
