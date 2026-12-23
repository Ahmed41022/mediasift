"""Read the metadata organizing needs (the time taken, the camera) before planning.

Dates come from EXIF first (``organize.dates``), but metadata is otherwise only read along
with the perceptual hashes of the similar-picture search. Without this pass a library that
was never searched for similar pictures would be organized by file names and modified times
alone, silently. Reading metadata is cheap (headers, no pixels) and is stored like any
metadata, valid while the file keeps its size and time; files never change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable, Iterator

from mediasift.core.errors import MediaSiftError, ReaderError
from mediasift.core.plugins import Reader
from mediasift.core.types import FileRecord
from mediasift.db.connection import Database
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.hashing.exact import check_unchanged
from mediasift.jobs.context import JobContext
from mediasift.jobs.runner import run_bounded

log = logging.getLogger(__name__)

STAGE_METADATA = "reading dates"
BATCH = 200


def ensure_metadata(
    db: Database,
    job: JobContext,
    readers: Iterable[Reader],
    *,
    workers: int = 0,
    only: Collection[int] | None = None,
) -> int:
    """Read and store the metadata of present files that lack it. Returns how many were stored.

    A file that cannot be read, or that changed while it was read, is skipped and tried again
    next time; it is then dated by its name or its modified time. Readers whose optional
    library is missing are skipped. ``only`` limits the pass to those file ids. Cancelling
    keeps what was stored.
    """
    repo = MetadataRepo(db)
    usable = [reader for reader in readers if reader.available()]

    def lacking(reader: Reader) -> Iterator[FileRecord]:
        for record in _lacking(repo, reader):
            if only is None or record.id in only:
                yield record

    total = sum(1 for reader in usable for _ in lacking(reader))
    stored = 0
    with job.stage(STAGE_METADATA, total) as stage:
        for reader in usable:
            batch: list[MetadataValue] = []
            outcomes = run_bounded(
                lacking(reader),
                _reader_of(reader),
                job=job,
                workers=workers,
                file_of=lambda record: record,
                hdd_workers=0,  # one short read a file: more readers cost no more seeks
            )
            for outcome in outcomes:
                stage.advance(1, errors=0 if outcome.ok else 1)
                if outcome.ok and outcome.value is not None:
                    batch.append(outcome.value)
                elif outcome.error is not None:
                    log.debug("no metadata for %s: %s", outcome.item.path, outcome.error)
                if len(batch) >= BATCH:
                    stored += repo.put_many(batch)
                    batch = []
            if batch:
                stored += repo.put_many(batch)
    return stored


def _lacking(repo: MetadataRepo, reader: Reader) -> Iterator[FileRecord]:
    return repo.iter_lacking(reader.name, reader.version, extensions=reader.extensions)


def _reader_of(reader: Reader) -> Callable[[FileRecord], MetadataValue]:
    def read(record: FileRecord) -> MetadataValue:
        try:
            found = reader.read_metadata(record.path)
            # Metadata of a file that changed while it was read is never kept.
            check_unchanged(record.path, record.signature)
        except (MediaSiftError, OSError) as exc:
            raise ReaderError(str(exc)) from exc
        sig = record.signature
        return MetadataValue(record.id, reader.name, reader.version, found, sig.size, sig.mtime_ns)

    return read
