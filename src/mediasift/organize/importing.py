"""The import plan: which files of a source are new to the library, and where they go.

A source is a folder outside the library: a card, a phone mounted as a drive, any folder. It
is only read. Planning walks it like a scan (links are not followed; hidden and system
folders, quarantines and the library's own folder are skipped; media files only, by the
scanner's rules), reads each file's metadata (headers only) for its date, and places it at
``target / template`` like organizing, with the same template, dates and collision rules.

Known content is skipped and reported with the file it matches:

* ``in_library``: the bytes are already in a present file of an enabled root, imported
  earlier or found by a scan. Sizes are compared first; only for an equal size are the full
  hashes (BLAKE2b, as ``match.exact`` stores them) compared. A library file must still be
  what the index recorded (looked at on disk, like every exact match), or it does not count:
  a photo is then imported rather than trusted to a file that changed or went.
* ``in_source``: the same bytes appear earlier in the source (by path), which is imported once.

Nothing here changes a file, and nothing in the operation log. The one write is to the cache
of hashes: a library file hashed to compare with the source keeps its hash, as a scan would
(only when the library is open for writing). The same source and library on the same disk
always give the same plan, which is what the dry run shows and what ``actions.importing``
then carries out, checking every file again first.

The source must not be in the library (that is organizing, not importing): it is refused
(``source_in_library``). A folder of the library inside the source is not walked
(``library_folder``). The target must lie in an enabled root that is not read-only, outside
any quarantine and without links on the way, as for organizing.
"""

from __future__ import annotations

import logging
import os
import stat as stat_module
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from mediasift.core import paths
from mediasift.core.config import ScanSettings
from mediasift.core.errors import FileChanged, JobCancelled, MediaSiftError, SafetyError
from mediasift.core.paths import QUARANTINE_FOLDER, display_path, fs_path
from mediasift.core.plugins import Reader
from mediasift.core.types import FileRecord, FileSignature, MediaMetadata, MediaType, Root
from mediasift.db._util import chunked
from mediasift.db.connection import Database
from mediasift.db.dates import DateShift, DateShiftsRepo
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import ENABLED, FilesRepo
from mediasift.db.roots import RootsRepo
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION, check_unchanged, full_hash
from mediasift.jobs.context import JobContext
from mediasift.jobs.runner import run_bounded
from mediasift.organize.dates import DateInfo, resolve_date
from mediasift.organize.plan import Refusal, find_target, list_folder
from mediasift.organize.templates import Change, FileFacts, MusicTags, NamePlanner, Template
from mediasift.readers.registry import reader_for
from mediasift.scan.rules import Rules
from mediasift.scan.walker import Walker

log = logging.getLogger(__name__)

STAGE_LOOK = "looking"
STAGE_DATES = "reading dates"
STAGE_COMPARE = "comparing"
STAGE_PLAN = "planning"

IN_LIBRARY = "in_library"
IN_SOURCE = "in_source"


@dataclass(frozen=True, slots=True)
class SourceFile:
    """A media file of the source as planning saw it. ``full_hash`` when it was hashed."""

    path: Path
    rel_path: Path
    media_type: MediaType
    signature: FileSignature
    full_hash: bytes | None = None


@dataclass(frozen=True, slots=True)
class PlannedImport:
    """One new file and the free place chosen for it."""

    file: SourceFile
    destination: Path
    date: DateInfo
    changes: tuple[Change, ...] = ()


@dataclass(frozen=True, slots=True)
class KnownContent:
    """A source file that is not imported because its bytes are already there.

    ``code`` is ``in_library`` (``match`` is that library file, ``file_id`` its row) or
    ``in_source`` (``match`` is the source file imported instead).
    """

    file: SourceFile
    code: str
    match: Path
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class ImportPlan:
    """What an import would copy, and where. Deterministic for the same source and library."""

    source: Path
    target: Path
    target_root: Root
    template: str
    files: tuple[PlannedImport, ...]
    known: tuple[KnownContent, ...] = ()
    refused: tuple[Refusal, ...] = ()


def import_plan(
    db: Database,
    source: str | os.PathLike[str],
    target: str | os.PathLike[str],
    template: Template | str,
    *,
    readers: Iterable[Reader] = (),
    settings: ScanSettings | None = None,
    media_types: Collection[MediaType] | None = None,
    job: JobContext | None = None,
    not_after: datetime | None = None,
    workers: int = 0,
) -> ImportPlan:
    """Plan to copy the new media files of ``source`` to ``target / template``.

    ``readers`` give the dates (none: names and modified times only); ``settings`` are the
    scanner's rules (hidden files, patterns, smallest size). Raises ``SafetyError`` for a
    source that cannot be imported (``source_in_library``, ``missing``, ``not_regular``) or a
    target that cannot be used (see ``organize_plan``), ``TemplateError`` for a bad template
    and ``JobCancelled`` when stopped.
    """
    job = job or JobContext()
    parsed = template if isinstance(template, Template) else Template.parse(template)
    target_root, folder = find_target(db, Path(target))
    top = check_source(db, Path(source))
    refused: list[Refusal] = []
    found = _Walk(db, top, settings or ScanSettings(), media_types, refused).run(job)
    known_metadata = _read_metadata(found, readers, job, workers)
    new, known = _Compare(db, job, refused).run(found)
    placer = _Placer(folder, parsed, top.name, refused)
    latest = not_after if not_after is not None else datetime.now() + timedelta(days=1)
    shifts = DateShiftsRepo(db).list()
    with job.stage(STAGE_PLAN, len(new)) as stage:
        for file in new:
            if job.cancelled:
                raise JobCancelled("cancelled")
            placer.add(file, known_metadata.get(file.path), shifts, latest)
            stage.advance(current=display_path(file.path))
    return ImportPlan(
        top, folder, target_root, parsed.text, tuple(placer.files), tuple(known), tuple(refused)
    )


# --- the source -----------------------------------------------------------------------


def check_source(db: Database, source: Path) -> Path:
    """The source as a real folder path, refused when it cannot be imported from."""
    shown = display_path(source)
    real = paths.resolve(source)
    try:
        st = os.lstat(fs_path(real))
    except (OSError, ValueError) as exc:
        raise SafetyError(f"{shown} cannot be reached: {exc}", code="missing") from exc
    if not stat_module.S_ISDIR(st.st_mode) or paths.is_link_like(st):
        raise SafetyError(f"{shown} is not a folder", code="not_regular")
    for root in RootsRepo(db).list():
        if paths.same_location(real, root.path) or paths.is_within(real, root.path):
            raise SafetyError(
                f"{shown} is in {display_path(root.path)}, a folder of the library; organize "
                "it instead of importing it",
                code="source_in_library",
            )
    return real


class _Walk:
    """The media files of the source, in a stable order: by path bytes."""

    def __init__(
        self,
        db: Database,
        top: Path,
        settings: ScanSettings,
        media_types: Collection[MediaType] | None,
        refused: list[Refusal],
    ) -> None:
        self._top = top
        self._media_types = media_types
        self._refused = refused
        self._source = Root(id=0, path=top, case_sensitive=paths.is_case_sensitive(top))
        self._rules = Rules.for_root(settings, self._source, library=db.directory)
        self._inner = [r.path for r in RootsRepo(db).list() if paths.is_within(r.path, top)]
        for inner in self._inner:
            message = f"{display_path(inner)} is a folder of the library; it is not imported"
            refused.append(Refusal(inner, "library_folder", message))

    def run(self, job: JobContext) -> list[SourceFile]:
        walker = Walker(self._source, self._rules, job)
        found: list[SourceFile] = []
        with job.stage(STAGE_LOOK) as stage:
            for entry in walker.files():
                if self._media_types is not None and entry.media_type not in self._media_types:
                    continue
                path = self._top / entry.rel
                if any(paths.is_within(path, inner) for inner in self._inner):
                    continue
                looked = self._look(path, Path(entry.rel), entry.media_type)
                if looked is not None:
                    found.append(looked)
                    stage.advance(current=display_path(path))
        for issue in walker.take_issues():
            self._refused.append(Refusal(Path(issue.path), "unreadable", issue.message))
        found.sort(key=lambda file: paths.path_to_bytes(file.rel_path))
        return found

    def _look(self, path: Path, rel: Path, media: MediaType) -> SourceFile | None:
        """The file's full signature (a listing on Windows has no identity)."""
        try:
            st = os.lstat(fs_path(path))
        except FileNotFoundError:
            return None
        except OSError as exc:
            self._refuse(path, "unreadable", f"{display_path(path)}: {exc.strerror or exc}")
            return None
        if paths.is_link_like(st) or not stat_module.S_ISREG(st.st_mode):
            return None
        if paths.is_placeholder(st):
            self._refuse(path, "is_placeholder", f"the content of {display_path(path)} is not here")
            return None
        return SourceFile(path, rel, media, paths.signature(st))

    def _refuse(self, path: Path, code: str, message: str) -> None:
        self._refused.append(Refusal(path, code, message))


def _read_metadata(
    files: Sequence[SourceFile], readers: Iterable[Reader], job: JobContext, workers: int
) -> dict[Path, MediaMetadata]:
    """Metadata of the files a reader can read. A file that cannot be read is dated by its
    name or modified time, like any file without metadata."""
    usable = [reader for reader in readers if reader.available()]
    chosen = [(f, r) for f in files if (r := reader_for(f.path, usable)) is not None]
    found: dict[Path, MediaMetadata] = {}

    def read(pair: tuple[SourceFile, Reader]) -> MediaMetadata:
        file, reader = pair
        metadata = reader.read_metadata(file.path)
        check_unchanged(file.path, file.signature)
        return metadata

    with job.stage(STAGE_DATES, len(chosen)) as stage:
        outcomes = run_bounded(
            chosen,
            read,
            job=job,
            workers=workers,
            file_of=lambda pair: pair[0],
            hdd_workers=0,  # one short read a file: more readers cost no more seeks
        )
        for outcome in outcomes:
            stage.advance(errors=0 if outcome.ok else 1)
            if outcome.ok and outcome.value is not None:
                found[outcome.item[0].path] = outcome.value
            elif outcome.error is not None:
                log.debug("no metadata for %s: %s", outcome.item[0].path, outcome.error)
    return found


# --- known content --------------------------------------------------------------------


@dataclass(slots=True)
class _Library:
    """Present files of enabled roots by size, and their full hashes as far as known."""

    by_size: dict[int, list[FileRecord]] = field(default_factory=dict)
    hashes: dict[int, bytes | None] = field(default_factory=dict)


class _Compare:
    """Sorts the source files into new ones and known content, hashing only what it must."""

    def __init__(self, db: Database, job: JobContext, refused: list[Refusal]) -> None:
        self._db = db
        self._job = job
        self._refused = refused
        self._computed: list[FeatureValue] = []

    def run(self, found: Sequence[SourceFile]) -> tuple[list[SourceFile], list[KnownContent]]:
        sizes: dict[int, int] = {}
        for file in found:
            sizes[file.signature.size] = sizes.get(file.signature.size, 0) + 1
        library = self._library(sizes)
        needed = [
            file
            for file in found
            if sizes[file.signature.size] > 1 or file.signature.size in library.by_size
        ]
        new: list[SourceFile] = []
        known: list[KnownContent] = []
        first: dict[bytes, SourceFile] = {}
        with self._job.stage(STAGE_COMPARE, len(needed)) as stage:
            for file in found:
                if file.signature.size not in library.by_size and sizes[file.signature.size] < 2:
                    new.append(file)
                    continue
                digest = self._hash(file)
                stage.advance(current=display_path(file.path))
                if digest is None:
                    continue
                hashed = replace(file, full_hash=digest)
                match = self._in_library(file, digest, library)
                if match is not None:
                    known.append(KnownContent(hashed, IN_LIBRARY, match.path, match.id))
                elif digest in first:
                    known.append(KnownContent(hashed, IN_SOURCE, first[digest].path))
                else:
                    first[digest] = hashed
                    new.append(hashed)
        self._keep_computed()
        return new, known

    def _library(self, sizes: dict[int, int]) -> _Library:
        library = _Library()
        files = FilesRepo(self._db)
        for chunk in chunked(sorted(sizes)):
            params = {f"size{n}": size for n, size in enumerate(chunk)}
            names = ", ".join(f":{name}" for name in params)
            where = f"f.status = 'present' AND {ENABLED} AND f.size IN ({names})"
            for record in files.iter_where(where, params):
                library.by_size.setdefault(record.signature.size, []).append(record)
        ids = [r.id for records in library.by_size.values() for r in records]
        library.hashes.update(FeaturesRepo(self._db).get_many(ids, FEATURE_FULL, FULL_VERSION))
        return library

    def _hash(self, file: SourceFile) -> bytes | None:
        """The full hash of a source file; a file that cannot be read is refused."""
        try:
            return full_hash(file.path, file.signature, self._job.cancel)
        except JobCancelled:
            raise
        except FileChanged as exc:
            self._refused.append(Refusal(file.path, "changed", f"{exc}; it is not imported"))
        except (MediaSiftError, OSError) as exc:
            message = f"{display_path(file.path)} cannot be read: {exc}"
            self._refused.append(Refusal(file.path, "unreadable", message))
        return None

    def _in_library(self, file: SourceFile, digest: bytes, library: _Library) -> FileRecord | None:
        """A library file with the same content that is still what the index recorded."""
        for record in library.by_size.get(file.signature.size, []):
            if self._library_hash(record, library) == digest:
                return record
        return None

    def _library_hash(self, record: FileRecord, library: _Library) -> bytes | None:
        """The stored full hash, or one computed now, of a file that has not changed."""
        try:
            check_unchanged(record.path, record.signature)
        except (MediaSiftError, OSError):
            return None
        if record.id in library.hashes:
            return library.hashes[record.id]
        try:
            digest = full_hash(record.path, record.signature, self._job.cancel)
        except JobCancelled:
            raise
        except (MediaSiftError, OSError):
            digest = None
        library.hashes[record.id] = digest
        if digest is not None:
            sig = record.signature
            value = FeatureValue(
                record.id, FEATURE_FULL, FULL_VERSION, digest, sig.size, sig.mtime_ns
            )
            self._computed.append(value)
        return digest

    def _keep_computed(self) -> None:
        """Store the library hashes computed here, so the next import need not read again."""
        if self._computed and self._db.writable:
            FeaturesRepo(self._db).put_many(self._computed)


# --- placing --------------------------------------------------------------------------


class _Placer:
    """Places new files one by one with one ``NamePlanner`` for the whole target."""

    def __init__(
        self, folder: Path, template: Template, source_name: str, refused: list[Refusal]
    ) -> None:
        self._folder = folder
        self._template = template
        self._source_name = source_name
        self._refused = refused
        self._planner = NamePlanner(list_folder(folder))
        self.files: list[PlannedImport] = []

    def add(
        self,
        file: SourceFile,
        metadata: MediaMetadata | None,
        shifts: Sequence[DateShift],
        not_after: datetime,
    ) -> None:
        # Not a file of the library: root 0 holds no shift but those by camera.
        record = FileRecord(0, 0, file.path, file.rel_path, file.media_type, file.signature)
        date = resolve_date(record, metadata, shifts, not_after=not_after)
        facts = FileFacts(
            name=file.rel_path.name,
            taken_at=date.local,
            media_type=file.media_type,
            make=None if metadata is None else metadata.camera_make,
            model=None if metadata is None else metadata.camera_model,
            root=self._source_name,
            tags=MusicTags.of(metadata),
        )
        placement = self._planner.place(self._template.render(facts))
        if any(part.casefold() == QUARANTINE_FOLDER for part in placement.path.parts):
            message = f"{display_path(file.path)} would go into a quarantine folder"
            self._refused.append(Refusal(file.path, "in_quarantine", message))
            return
        destination = self._folder.joinpath(*placement.path.parts)
        self.files.append(PlannedImport(file, destination, date, placement.changes))


__all__ = [
    "IN_LIBRARY",
    "IN_SOURCE",
    "ImportPlan",
    "KnownContent",
    "PlannedImport",
    "SourceFile",
    "check_source",
    "import_plan",
]
