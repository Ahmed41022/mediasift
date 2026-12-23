"""Perceptual features and metadata of every image in the library, in one pass.

Each picture is loaded once, reduced to ``MAX_SIDE`` by its reader, and all perceptual
features are computed and stored together under one version, so a file lacking ``phash``
lacks them all. Its metadata (size, date taken, camera), which the burst and keeper rules
need, is read in the same pass: the reader interface reads metadata and pixels in two
separate calls, so that is a second open of the file, but only its header is read again.

Readers come in through ``reader_for`` rather than being imported here: readers and hashing
are on the same layer and may not import each other. ``readers.registry.reader_for`` is
the usual argument.
"""

from __future__ import annotations

import logging
from collections import Counter, deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.core.errors import ReaderError
from mediasift.core.plugins import Reader
from mediasift.core.types import FileRecord, MediaType
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.hashing.exact import check_unchanged
from mediasift.hashing.perceptual import (
    FEATURE_PHASH,
    PERCEPTUAL_VERSION,
    VERSIONS,
    PerceptualHasher,
)
from mediasift.hashing.store import FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

STAGE_IMAGES = "image features"

MAX_SIDE = 512
"""Longer side the readers reduce pictures to before hashing.

Every hash works on a 64x64 area average, so 512 pixels leave each grid cell at least 8x8
pixels to average for any aspect ratio up to 1:8, which removes noise and JPEG blocks. It is
also what makes loading cheap: JPEG decoding at 1/8 scale gives about this size for phone
photos. Border trimming looks at the same pixels, and bars thinner than a pixel at this
size are not worth trimming.
"""

HDD_PICTURES = 2
"""Pictures of one hard disk worked on at a time: one is decoded while the other is read.

From a model of a hard disk (``tests/jobs/disk_model.py``), not from a real one. There, two were the
best number for photos of 2 to 4 MB when the system reads small pieces (250 kB) at a time; with
pieces of 1 MB more would be better."""

# Metadata waiting to be written, flushed in batches of this size.
_METADATA_BATCH = 200

ReaderLookup = Callable[[Path], Reader | None]


@dataclass(slots=True)
class ImageFeatureSummary(FeatureSummary):
    """A :class:`FeatureSummary` with the files that were skipped and the metadata stored.

    ``unavailable`` files need a reader whose optional library is missing (or have no reader
    at all). They are not issues: nothing is stored for them, so they are picked up once the
    library is installed. ``unavailable_extensions`` says which kinds they were.
    """

    unavailable: int = 0
    unavailable_extensions: set[str] = field(default_factory=set)
    metadata: int = 0


def ensure_image_features(
    db: Database,
    job: JobContext,
    *,
    reader_for: ReaderLookup,
    workers: int = 0,
    max_side: int = MAX_SIDE,
) -> ImageFeatureSummary:
    """Compute and store the perceptual features of present images that lack them.

    Errors follow :func:`hashing.store.ensure_features`: a corrupt picture is stored as an
    error of every perceptual feature and not tried again until it changes; a locked or
    changed file is reported and tried again next time. Metadata that cannot be read does not
    fail a picture that could be loaded. A cancelled job keeps what was finished.
    """
    hasher = PerceptualHasher()
    features = FeaturesRepo(db)
    readers = _Readers(reader_for)
    metadata = _MetadataSink(MetadataRepo(db))
    skipped: Counter[str] = Counter()

    def lacking() -> Iterator[FileRecord]:
        return features.iter_lacking(FEATURE_PHASH, PERCEPTUAL_VERSION, [MediaType.IMAGE])

    def readable() -> Iterator[FileRecord]:
        for record in lacking():
            job.raise_if_cancelled()
            if readers.usable(record.path) is None:
                skipped[record.path.suffix.lower()] += 1
                continue
            metadata.flush(_METADATA_BATCH)  # on the caller's thread, between items
            yield record

    def compute(record: FileRecord) -> Mapping[str, bytes]:
        reader = readers.usable(record.path)
        if reader is None:  # the library went away meanwhile: try again next time
            raise ReaderError("no reader is available for this file", kind="unavailable")
        values = hasher.compute(reader.load_image(record.path, max_side))
        try:
            found = reader.read_metadata(record.path)
        except ReaderError as exc:
            log.debug("no metadata for %s: %s", record.path, exc)
        else:
            # Checked here too, so metadata of a file that changed meanwhile is never kept.
            check_unchanged(record.path, record.signature)
            sig = record.signature
            metadata.add(
                MetadataValue(record.id, reader.name, reader.version, found, sig.size, sig.mtime_ns)
            )
        return values

    total = sum(1 for record in lacking() if readers.usable(record.path) is not None)
    try:
        with job.stage(STAGE_IMAGES, total) as stage:
            summary = ensure_features(
                db,
                readable(),
                compute,
                VERSIONS,
                job=job,
                stage=stage,
                workers=workers,
                hdd_workers=HDD_PICTURES,
            )
    finally:
        metadata.flush(0)
    return ImageFeatureSummary(
        computed=summary.computed,
        changed=summary.changed,
        issue_count=summary.issue_count,
        issues=summary.issues,
        unavailable=skipped.total(),
        unavailable_extensions=set(skipped),
        metadata=metadata.written,
    )


class _Readers:
    """Reader by extension, with ``available()`` asked once per reader and run.

    Readers check their optional library on every call, which is an import attempt each time
    when it is missing; once per run is enough. Read from worker threads: the worst a race
    does is ask twice.
    """

    def __init__(self, reader_for: ReaderLookup) -> None:
        self._reader_for = reader_for
        self._available: dict[str, bool] = {}

    def usable(self, path: Path) -> Reader | None:
        reader = self._reader_for(path)
        if reader is None:
            return None
        known = self._available.get(reader.name)
        if known is None:
            known = self._available[reader.name] = reader.available()
        return reader if known else None


class _MetadataSink:
    """Metadata read by workers, written by the caller's thread in batches.

    ``deque`` appends and pops are atomic, so workers need no lock.
    """

    def __init__(self, repo: MetadataRepo) -> None:
        self._repo = repo
        self._pending: deque[MetadataValue] = deque()
        self.written = 0

    def add(self, value: MetadataValue) -> None:
        self._pending.append(value)

    def flush(self, at_least: int) -> None:
        """Write what is waiting when there are at least ``at_least`` (0: anything)."""
        if not self._pending or len(self._pending) < at_least:
            return
        batch = []
        while self._pending:
            batch.append(self._pending.popleft())
        self._repo.put_many(batch)
        self.written += len(batch)
