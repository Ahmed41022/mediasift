"""The organize plan: where each file of the chosen roots goes. Planning only.

Nothing here changes a file or the database. The library is read, and the folders of the
target are listed (lazily, each at most once) so that every name already there stays taken.
The same library on the same disk always gives the same plan, which is what the dry run shows
and what ``actions.move`` then carries out, checking every file again first.

For each file the plan says where it is, where it goes, the date used and where that came from
(and a conflict with the file name, if any), every change the template's safety rules made to
the name, and whether the file is already in place. A file whose name would change only in
case, on a root that ignores case, counts as in place: such a rename cannot be done without
replacing, and changes nothing a person would look for.

The target must lie in an enabled root that is not read-only, outside any quarantine and
without links on the way; otherwise the whole plan is refused (``SafetyError``), saying to add
it as a folder first. Within the plan, refused with a code each:

* ``root_read_only`` and ``root_disabled``: a chosen root whose files may not move (once per
  root, not once per file);
* ``in_quarantine``: a file in a quarantine folder, or a destination that would be in one.

Only present files are planned; missing ones are not there to move.
"""

from __future__ import annotations

import os
import stat as stat_module
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from mediasift.core import paths
from mediasift.core.errors import SafetyError
from mediasift.core.paths import QUARANTINE_FOLDER, display_path, fs_path
from mediasift.core.types import FileRecord, MediaMetadata, MediaType, Root
from mediasift.db._util import chunked
from mediasift.db.connection import Database
from mediasift.db.dates import DateShiftsRepo
from mediasift.db.files import FilesRepo, media_filter
from mediasift.db.metadata import MetadataRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.organize.dates import DateInfo, resolve_date
from mediasift.organize.templates import (
    Change,
    FileFacts,
    ListFolder,
    Listing,
    MusicTags,
    NamePlanner,
    RenderedPath,
    Template,
    name_key,
)

STAGE = "planning"
CASE_ONLY = "only the case of the name would change, so it stays as it is"


@dataclass(frozen=True, slots=True)
class PlannedFile:
    """One file and the place chosen for it. ``destination`` is ``file.path`` when in place."""

    file: FileRecord
    destination: Path
    in_place: bool
    date: DateInfo
    changes: tuple[Change, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class Refusal:
    """Something the plan will not move, and why. ``code`` is short and stable."""

    path: Path
    code: str
    message: str
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class OrganizePlan:
    """Where the files go. Deterministic for the same library and disk."""

    target: Path
    target_root: Root
    template: str
    files: tuple[PlannedFile, ...]
    refused: tuple[Refusal, ...] = ()

    @property
    def moves(self) -> tuple[PlannedFile, ...]:
        """The files that change place."""
        return tuple(planned for planned in self.files if not planned.in_place)

    @property
    def in_place(self) -> tuple[PlannedFile, ...]:
        return tuple(planned for planned in self.files if planned.in_place)


@dataclass(frozen=True, slots=True)
class RenderedFile:
    """A file and the path the template gives it, before it is placed among the others."""

    file: FileRecord
    path: RenderedPath
    date: DateInfo


Refuse = Callable[[FileRecord, MediaMetadata | None], Refusal | None]
"""Whether a file stays out of the plan, and why."""
Arrange = Callable[[list[RenderedFile]], Iterable[RenderedFile]]
"""A last look at all paths together, before names are handed out."""


def organize_plan(
    db: Database,
    target: str | os.PathLike[str],
    template: Template | str,
    *,
    root_ids: Iterable[int] | None = None,
    media_types: Collection[MediaType] | None = None,
    job: JobContext | None = None,
    not_after: datetime | None = None,
) -> OrganizePlan:
    """Plan to move the present files of ``root_ids`` (every enabled root by default) to
    ``target / template``.

    Raises ``SafetyError`` (``target_outside_root``, ``root_disabled``, ``target_read_only``,
    ``in_quarantine``, ``is_link``, ``not_regular``) for a target that cannot be used,
    ``TemplateError`` for a bad template, ``LibraryError`` for an unknown root and
    ``JobCancelled`` when stopped. ``not_after`` bounds dates in file names (see ``dates``).
    """
    return build_plan(
        db,
        target,
        template,
        root_ids=root_ids,
        media_types=media_types,
        job=job,
        not_after=not_after,
    )


def build_plan(
    db: Database,
    target: str | os.PathLike[str],
    template: Template | str,
    *,
    root_ids: Iterable[int] | None = None,
    media_types: Collection[MediaType] | None = None,
    job: JobContext | None = None,
    not_after: datetime | None = None,
    refuse: Refuse | None = None,
    arrange: Arrange | None = None,
) -> OrganizePlan:
    """``organize_plan`` with two places to step in, for plans of one kind of file (``music``).

    ``refuse`` keeps files out of the plan; ``arrange`` sees every path together and may
    change them before each file gets its final, unique name.
    """
    job = job or JobContext()
    parsed = template if isinstance(template, Template) else Template.parse(template)
    target_root, folder = find_target(db, Path(target))
    roots, refused = chosen_roots(db, root_ids)
    files, quarantined = present_files(db, roots, media_types)
    refused.extend(quarantined)
    builder = _Builder(target_root, folder, refused)
    latest = not_after if not_after is not None else datetime.now() + timedelta(days=1)
    shifts = DateShiftsRepo(db).list()
    root_names = {root.id: root.path.name for root in roots}

    def rendered() -> Iterator[RenderedFile]:
        for file, metadata in with_metadata(db, files):
            job.raise_if_cancelled()
            refusal = None if refuse is None else refuse(file, metadata)
            if refusal is None:
                date = resolve_date(file, metadata, shifts, not_after=latest)
                facts = _facts(file, metadata, date, root_names[file.root_id])
                yield RenderedFile(file, parsed.render(facts), date)
            else:
                refused.append(refusal)
            stage.advance(current=display_path(file.path))

    with job.stage(STAGE, len(files)) as stage:
        for item in rendered() if arrange is None else arrange(list(rendered())):
            job.raise_if_cancelled()
            builder.add(item)
    return OrganizePlan(folder, target_root, parsed.text, tuple(builder.files), tuple(refused))


def with_metadata(
    db: Database, files: Iterable[FileRecord]
) -> Iterator[tuple[FileRecord, MediaMetadata | None]]:
    """The files in order, each with its stored metadata."""
    metadata = MetadataRepo(db)
    for chunk in chunked(files):
        known = metadata.get_many(file.id for file in chunk)
        for file in chunk:
            yield file, known.get(file.id)


def _facts(
    file: FileRecord, metadata: MediaMetadata | None, date: DateInfo, root: str
) -> FileFacts:
    return FileFacts(
        name=file.rel_path.name,
        taken_at=date.local,
        media_type=file.media_type,
        make=None if metadata is None else metadata.camera_make,
        model=None if metadata is None else metadata.camera_model,
        root=root,
        tags=MusicTags.of(metadata),
    )


# --- the target -----------------------------------------------------------------------


def find_target(db: Database, target: Path) -> tuple[Root, Path]:
    """The root holding ``target``, and ``target`` as a path below that root's own path."""
    real = paths.resolve(target)
    for root in RootsRepo(db).list():
        if paths.same_location(real, root.path) or paths.is_within(real, root.path):
            return root, _below_root(root, real, target)
    raise SafetyError(
        f"{display_path(target)} is not in a folder of the library; add it, or a folder that "
        "holds it, as a folder first",
        code="target_outside_root",
    )


def _below_root(root: Root, real: Path, shown: Path) -> Path:
    if not root.enabled:
        raise SafetyError(f"{display_path(root.path)} is disabled", code="root_disabled")
    if root.read_only:
        raise SafetyError(f"{display_path(root.path)} is read-only", code="target_read_only")
    try:
        parts = real.relative_to(root.path).parts
    except ValueError:
        parts = None
    if parts is None or ".." in parts:
        raise SafetyError(
            f"{display_path(shown)} is reached through a link; use its real path",
            code="is_link",
        )
    if any(part.casefold() == QUARANTINE_FOLDER for part in parts):
        raise SafetyError(f"{display_path(shown)} is in a quarantine folder", code="in_quarantine")
    folder = root.path
    for part in parts:
        folder = folder / part
        _expect_folder_or_nothing(folder)
    return folder


def _expect_folder_or_nothing(folder: Path) -> None:
    try:
        st = os.lstat(fs_path(folder))
    except FileNotFoundError:
        return
    except OSError as exc:
        message = f"cannot look at {display_path(folder)}: {exc.strerror or exc}"
        raise SafetyError(message, code="unsupported") from exc
    if paths.is_link_like(st):
        raise SafetyError(f"{display_path(folder)} is a link", code="is_link")
    if not stat_module.S_ISDIR(st.st_mode):
        raise SafetyError(f"{display_path(folder)} is not a folder", code="not_regular")


# --- the files ------------------------------------------------------------------------


def chosen_roots(db: Database, root_ids: Iterable[int] | None) -> tuple[list[Root], list[Refusal]]:
    """Roots whose files may move, and a refusal for each chosen root whose files may not."""
    repo = RootsRepo(db)
    if root_ids is None:
        chosen = repo.list(enabled_only=True)
    else:
        chosen = [repo.get(root_id) for root_id in sorted(set(root_ids))]
    usable, refused = [], []
    for root in sorted(chosen, key=lambda r: r.id):
        shown = display_path(root.path)
        if not root.enabled:
            refused.append(Refusal(root.path, "root_disabled", f"{shown} is disabled"))
        elif root.read_only:
            message = f"{shown} is read-only, so its files stay where they are"
            refused.append(Refusal(root.path, "root_read_only", message))
        else:
            usable.append(root)
    return usable, refused


def present_files(
    db: Database, roots: Sequence[Root], media_types: Collection[MediaType] | None
) -> tuple[list[FileRecord], list[Refusal]]:
    """Present files of the roots in a stable order: by root, then by path bytes."""
    files = FilesRepo(db)
    found, refused = [], []
    condition, params = media_filter(media_types)
    for root in roots:
        where = f"f.root_id = :root AND f.status = 'present'{condition}"
        for record in files.iter_where(where, {**params, "root": root.id}):
            if any(part.casefold() == QUARANTINE_FOLDER for part in record.rel_path.parts):
                message = f"{display_path(record.path)} is in a quarantine folder"
                refused.append(Refusal(record.path, "in_quarantine", message, record.id))
            else:
                found.append(record)
    found.sort(key=lambda record: (record.root_id, paths.path_to_bytes(record.rel_path)))
    return found, refused


# --- placing --------------------------------------------------------------------------


class _Builder:
    """Places files one by one with one ``NamePlanner`` for the whole target."""

    def __init__(self, root: Root, folder: Path, refused: list[Refusal]):
        self._root = root
        self._folder = folder
        self._refused = refused
        self._below = folder.relative_to(root.path).parts
        self._planner = NamePlanner(list_folder(folder))
        self.files: list[PlannedFile] = []

    def add(self, rendered: RenderedFile) -> None:
        file = rendered.file
        current = self._current(file)
        placement = self._planner.place(rendered.path, current=current)
        if any(part.casefold() == QUARANTINE_FOLDER for part in placement.path.parts):
            message = f"{display_path(file.path)} would go into a quarantine folder"
            self._refused.append(Refusal(file.path, "in_quarantine", message, file.id))
            return
        in_place, note = placement.in_place, ""
        if not in_place and current is not None and self._case_only(placement.path, current):
            in_place, note = True, CASE_ONLY
        destination = file.path if in_place else self._folder.joinpath(*placement.path.parts)
        self.files.append(
            PlannedFile(file, destination, in_place, rendered.date, placement.changes, note)
        )

    def _current(self, file: FileRecord) -> PurePosixPath | None:
        """Where the file is now, below the target, if it is there."""
        parts = file.rel_path.parts
        if file.root_id != self._root.id or parts[: len(self._below)] != self._below:
            return None
        rest = parts[len(self._below) :]
        return PurePosixPath(*rest) if rest else None

    def _case_only(self, planned: PurePosixPath, current: PurePosixPath) -> bool:
        if self._root.case_sensitive:
            return False
        return name_key(planned.as_posix()) == name_key(current.as_posix())


def list_folder(top: Path) -> ListFolder:
    """What is in each folder below ``top``, for the ``NamePlanner``. Reads, never writes.

    Links and anything that is not a real folder count as files: a name that is taken,
    never a folder to put files in. A folder that cannot be listed lists as empty; the move
    itself never replaces anything, so a name missed here is refused then.
    """

    def listing(rel: PurePosixPath) -> Listing:
        folder = top.joinpath(*rel.parts)
        files: list[str] = []
        folders: list[str] = []
        try:
            with os.scandir(fs_path(folder)) as entries:
                for entry in entries:
                    st = entry.stat(follow_symlinks=False)
                    is_folder = stat_module.S_ISDIR(st.st_mode) and not paths.is_link_like(st)
                    (folders if is_folder else files).append(entry.name)
        except OSError:
            return Listing()
        return Listing(tuple(files), tuple(folders))

    return listing


__all__ = [
    "CASE_ONLY",
    "OrganizePlan",
    "PlannedFile",
    "Refusal",
    "RenderedFile",
    "build_plan",
    "chosen_roots",
    "find_target",
    "list_folder",
    "organize_plan",
    "present_files",
    "with_metadata",
]
