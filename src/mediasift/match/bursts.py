"""Bursts: several shots of one moment, from which the user picks the best.

A burst is a run of pictures from one camera, each taken within ``burst_seconds`` of the one
before and looking like it (pHash within ``BURST_PHASH`` bits and colour signatures within
``BURST_COLOUR``; measured bursts of generated scenes are 4 to 20 bits and 0.29 to 0.74
apart). A new subject, or a pause longer than the gap, starts a new run. Runs of two or more
are stored as :attr:`MatchKind.BURST` groups.

Rules that keep it conservative:

* Pictures without a date taken are never in a burst: file times say when a copy was made.
* "Same camera" means equal make and model (ignoring case and spacing). Pictures with
  neither are only compared with others without either in the same folder.
* Times are compared as the camera wrote them; a picture whose time carries a UTC offset is
  only compared with others that carry one.
* Low-detail pictures are left out, as in the similar matcher: their hashes are noise.
* Identical files (equal stored full hashes) count once, by the smallest file id: copies are
  the exact matcher's business, and a backup of a burst must not double it.

Bursts are independent of similar-image groups: a shot may be in both, since a burst is
about choosing one moment and a similar group about copies of one picture. Nothing here
decides what to remove; the keeper leaves burst members undecided for the user.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePath

import numpy as np

from mediasift.core.types import MatchGroup, MatchKind, MatchMember, MediaMetadata
from mediasift.db._util import chunked
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.db.metadata import MetadataRepo
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.hashing.images import ImageFeatureSummary, ReaderLookup, ensure_image_features
from mediasift.hashing.perceptual import colour_distance
from mediasift.jobs.context import JobContext
from mediasift.match.similar import CONFIDENCE_BITS, ImageFeatures, load_image_features
from mediasift.readers.registry import reader_for as default_reader_for

log = logging.getLogger(__name__)

STAGE_BURSTS = "finding bursts"

_TOGETHER = 1000
"""Pictures whose metadata is looked at together."""

DEFAULT_SECONDS = 5
BURST_PHASH = 22
BURST_COLOUR = 0.9

# Which pictures may be in one burst: the camera, or the folder when it is unknown, and
# whether times carry an offset.
_Camera = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Shot:
    """One dated picture: its feature row, file id, camera and time."""

    row: int
    file_id: int
    camera: _Camera
    taken: datetime
    label: str | None


@dataclass(frozen=True, slots=True)
class BurstResult:
    """Counts of a finished run. The groups themselves are in the library."""

    run: MatchRun
    groups: int
    shots: int
    dated: int
    features: ImageFeatureSummary = field(default_factory=ImageFeatureSummary)


class BurstMatcher:
    """Finds bursts among the present images of enabled roots."""

    name = "burst"
    version = 1

    def __init__(
        self,
        db: Database,
        *,
        burst_seconds: int = DEFAULT_SECONDS,
        workers: int = 0,
        reader_for: ReaderLookup = default_reader_for,
    ) -> None:
        if burst_seconds < 0:
            raise ValueError("burst_seconds cannot be negative")
        self._db = db
        self._seconds = burst_seconds
        self._workers = workers
        self._reader_for = reader_for

    def run(self, job: JobContext) -> BurstResult:
        """Compute lacking features, find bursts and replace the stored burst groups.

        A cancelled run leaves the previous groups as they were and keeps the features.
        """
        summary = ensure_image_features(
            self._db, job, reader_for=self._reader_for, workers=self._workers
        )
        features = load_image_features(self._db, job)
        with job.stage(STAGE_BURSTS) as stage:
            shots = self._shots(features, job)
            runs = [run for run in self._runs(shots, features, job) if len(run) > 1]
            stage.advance(len(runs))
            sizes = {
                file_id: record.signature.size
                for file_id, record in FilesRepo(self._db)
                .get_many(shot.file_id for run in runs for shot in run)
                .items()
            }
            groups = []
            for run in runs:
                job.raise_if_cancelled()
                groups.append(_match_group(run, features, sizes))
            stored = MatchesRepo(self._db).replace_run(
                MatchKind.BURST,
                _checked(groups, job),
                matcher=self.name,
                matcher_version=self.version,
                params={"burst_seconds": self._seconds},
            )
        log.info("bursts: %d groups among %d dated pictures", len(groups), len(shots))
        return BurstResult(
            run=stored,
            groups=len(groups),
            shots=sum(len(run) for run in runs),
            dated=len(shots),
            features=summary,
        )

    def _shots(self, features: ImageFeatures, job: JobContext) -> list[Shot]:
        """Dated, detailed pictures in shooting order per camera; one of each set of copies."""
        usable = np.flatnonzero(~features.low_detail)
        # In the order of the file ids: the copy with the lowest one stands for the others.
        usable = usable[np.argsort(features.ids[usable], kind="stable")]
        rows = dict(zip(features.ids[usable].tolist(), usable.tolist(), strict=True))
        seen: set[bytes] = set()
        shots: list[Shot] = []
        # Some at a time: the metadata of a whole library does not have to be held.
        for file_ids in chunked(rows, _TOGETHER):
            job.raise_if_cancelled()
            metadata = MetadataRepo(self._db).get_many(file_ids)
            dated = {
                file_id: (meta, taken)
                for file_id in file_ids
                if (meta := metadata.get(file_id)) is not None and (taken := meta.taken_at)
            }
            records = FilesRepo(self._db).get_many(dated)
            full = FeaturesRepo(self._db).get_many(dated, FEATURE_FULL, FULL_VERSION)
            for file_id, (meta, taken) in dated.items():
                digest = full.get(file_id)
                if digest is not None:
                    if digest in seen:
                        continue
                    seen.add(digest)
                record = records[file_id]
                camera, label = _camera(meta, record.root_id, record.rel_path)
                if taken.tzinfo is not None:
                    camera = (*camera, "with offset")
                    taken = taken.astimezone(UTC).replace(tzinfo=None)
                shots.append(Shot(rows[file_id], file_id, camera, taken, label))
        shots.sort(key=lambda shot: (shot.camera, shot.taken, shot.file_id))
        return shots

    def _runs(
        self, shots: Sequence[Shot], features: ImageFeatures, job: JobContext
    ) -> Iterator[list[Shot]]:
        """Maximal runs of shots, each close in time to and looking like the one before."""
        current: list[Shot] = []
        for shot in shots:
            job.raise_if_cancelled()
            if current and self._continues(current[-1], shot, features):
                current.append(shot)
                continue
            if current:
                yield current
            current = [shot]
        if current:
            yield current

    def _continues(self, before: Shot, shot: Shot, features: ImageFeatures) -> bool:
        if before.camera != shot.camera:
            return False
        if (shot.taken - before.taken).total_seconds() > self._seconds:
            return False
        phash, colour = _step(before, shot, features)
        return phash <= BURST_PHASH and colour <= BURST_COLOUR


def _step(before: Shot, shot: Shot, features: ImageFeatures) -> tuple[int, float]:
    """pHash and colour distance between two shots."""
    phash = int(features.phash[before.row] ^ features.phash[shot.row]).bit_count()
    colour = colour_distance(features.colour_of(before.row), features.colour_of(shot.row))
    return phash, colour


def _clean(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _camera(meta: MediaMetadata, root_id: int, rel_path: PurePath) -> tuple[_Camera, str | None]:
    """What a picture's burst partners must share, and the camera's name for the evidence."""
    make, model = _clean(meta.camera_make), _clean(meta.camera_model)
    if make or model:
        label = " ".join(part for part in (meta.camera_make, meta.camera_model) if part)
        return ("camera", make, model), label.strip()
    return ("folder", str(root_id), rel_path.parent.as_posix()), None


def _match_group(run: list[Shot], features: ImageFeatures, sizes: Mapping[int, int]) -> MatchGroup:
    """A burst in shooting order: ``distance`` is seconds after the first shot.

    Which shot is kept is the user's choice, so ``reclaimable_bytes`` assumes the largest.
    """
    first = run[0].taken
    members = []
    worst = 0
    for index, shot in enumerate(run):
        evidence: dict[str, object] = {"camera": shot.label}
        if index:
            phash, colour = _step(run[index - 1], shot, features)
            worst = max(worst, phash)
            evidence.update(phash=phash, colour=round(colour, 3))
        seconds = (shot.taken - first).total_seconds()
        evidence["seconds"] = seconds
        members.append(MatchMember(shot.file_id, seconds, evidence))
    member_sizes = [sizes.get(shot.file_id, 0) for shot in run]
    return MatchGroup(
        kind=MatchKind.BURST,
        members=tuple(members),
        confidence=round(max(0.0, 1.0 - worst / CONFIDENCE_BITS), 3),
        reclaimable_bytes=sum(member_sizes) - max(member_sizes),
    )


def _checked(groups: list[MatchGroup], job: JobContext) -> Iterator[MatchGroup]:
    for group in groups:
        job.raise_if_cancelled()
        yield group
    job.raise_if_cancelled()
