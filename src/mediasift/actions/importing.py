"""Import: copy new files from outside the library into it, logged first, undoable.

The source (a card, a phone mounted as a drive, any folder) is only ever read. For every item
of a plan (``organize.importing``), as late as possible:

1. The destination lies in its enabled, writable root, outside any quarantine, and is free;
   its folders are created now. The source is still the file the plan saw.
2. The source is hashed, and an ``import`` is committed as ``pending``. A verified copy is
   made under a temporary name beside the destination (``fsops.copy_verified``: created
   exclusively, flushed, read back and hashed) and renamed into place without replacing
   anything. ``done`` is committed together with a new index row in the target's root, which
   carries the full hash, so the next import knows the content.
3. Anything that goes wrong before the copy is in place removes only the temporary copy.

A refusal skips the item with its code. A full disk stops the whole import, as does a source
that is gone (an unplugged card): every later file would fail the same way. Cancelling stops
between files, or inside a copy (whose temporary file is then removed). What was done stays
logged and can be undone: undo sends the imported copies to the quarantine of the target's
root, newest first, and never touches the source. A crash leaves ``pending`` rows and a
``running`` session, which ``recovery.recover`` settles on the next start; running the import
again then skips what was imported, as known content. Single-threaded on purpose, like
organizing.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mediasift.actions import fsops, manifest
from mediasift.actions.move import check_destination, expect_usable_target, expect_writable
from mediasift.actions.oplog import (
    CODE,
    IMPORTED_ID,
    MANIFEST,
    PLANNED,
    SESSION,
    TARGET_ROOT_ID,
    TEMP,
    WHERE,
    OperationLog,
    new_folder_name,
)
from mediasift.core.errors import (
    ActionError,
    FileChanged,
    JobCancelled,
    LibraryError,
    MediaSiftError,
    SafetyError,
)
from mediasift.core.paths import display_path, fs_path
from mediasift.core.types import FileSignature, FileStatus, Root, media_type_for
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.oplog import NewOperation, OpAction, Operation, OpState, SessionKind, SessionState
from mediasift.db.roots import RootsRepo
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

STAGE = "importing"
IMPORT = "import"
"""Backend name of an import: a verified copy from outside the library."""

DISK_FULL = "disk_full"
"""Code of the copy that found the disk full; the session stops after it."""


@dataclass(frozen=True, slots=True)
class ImportItem:
    """One file to import: where it is, the free place chosen for it, and how it looked.

    ``signature`` is the source as the plan saw it; ``full_hash`` is set when the plan hashed
    it (to compare it with the library), and the copy must then have that content.
    """

    source: Path
    destination: Path
    target_root_id: int
    signature: FileSignature
    full_hash: bytes | None = None


@dataclass(frozen=True, slots=True)
class ImportResult:
    """What happened to one file. ``code`` says why a skipped file was left alone.

    ``file_id`` is the index row of the imported copy; ``where`` is where a file that needs
    attention is.
    """

    source: Path
    destination: Path
    state: OpState
    operation_id: int | None = None
    file_id: int | None = None
    code: str | None = None
    message: str = ""
    where: Path | None = None


@dataclass(frozen=True, slots=True)
class ImportReport:
    """The outcome of an import session. ``session_id`` is None when there was nothing.

    ``stopped`` says why the session ended before the last file (a full disk, a source that
    is gone); ``not_reached`` files were then not looked at, and running the import again
    continues with them.
    """

    session_id: int | None
    state: SessionState
    results: tuple[ImportResult, ...] = ()
    stopped: str | None = None
    not_reached: int = 0
    problems: tuple[str, ...] = field(default_factory=tuple)

    def with_state(self, state: OpState) -> list[ImportResult]:
        return [result for result in self.results if result.state is state]

    @property
    def done(self) -> list[ImportResult]:
        return self.with_state(OpState.DONE)

    @property
    def skipped(self) -> list[ImportResult]:
        return self.with_state(OpState.SKIPPED)

    @property
    def failed(self) -> list[ImportResult]:
        return self.with_state(OpState.FAILED)

    @property
    def needs_attention(self) -> list[ImportResult]:
        return self.with_state(OpState.NEEDS_ATTENTION)


class _Stop(Exception):
    """The rest of the import would fail like this file: stop the session."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def import_files(
    db: Database,
    items: Sequence[ImportItem],
    job: JobContext | None = None,
    *,
    source: Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> ImportReport:
    """Copy the files of an import plan into the library. Refuses a library opened for reading.

    ``source`` is the folder imported from: when it is gone (or another volume is mounted in
    its place) the import stops instead of failing every file left. ``summary`` goes into the
    session (source, target and template, for people).
    """
    if not db.writable:
        raise LibraryError("the library is open for reading only; nothing was imported")
    job = job or JobContext()
    if not items:
        return ImportReport(None, SessionState.DONE)
    return _Run(db, items, job, source, summary or {}).run()


@dataclass(frozen=True, slots=True)
class _Prepared:
    target: Root
    current: FileSignature
    manifest: Path


class _Run:
    def __init__(
        self,
        db: Database,
        items: Sequence[ImportItem],
        job: JobContext,
        source: Path | None,
        summary: Mapping[str, Any],
    ) -> None:
        self._db = db
        self._items = items
        self._job = job
        self._source = source
        self._source_identity = None if source is None else _folder_identity(source)
        self._log = OperationLog(db)
        self._roots = {root.id: root for root in RootsRepo(db).list()}
        self._manifests: dict[int, Path] = {}
        self._results: list[ImportResult] = []
        session = self._log.repo.create_session(
            SessionKind.IMPORT, summary={**summary, "items": len(items)}
        )
        self._session_id = session.id
        self._folder = new_folder_name(session.id)
        self._log.repo.set_session_state(
            session.id, SessionState.RUNNING, summary={"folder": self._folder}
        )

    def run(self) -> ImportReport:
        cancelled, stopped, reached = False, None, 0
        with self._job.stage(STAGE, len(self._items)) as stage:
            for item in self._items:
                if self._job.cancelled:
                    cancelled = True
                    break
                try:
                    self._source_still_there()
                    reached += 1
                    self._one(item)
                except JobCancelled:
                    cancelled = True
                    break
                except _Stop as stop:
                    stopped = stop.reason
                    break
                stage.advance(current=display_path(item.source))
        state = self._final_state(cancelled, stopped)
        counts = {s.value: len(self._with(s)) for s in OpState}
        self._log.repo.set_session_state(
            self._session_id, state, summary={"counts": counts, "stopped": stopped}
        )
        return ImportReport(
            self._session_id,
            state,
            tuple(self._results),
            stopped,
            len(self._items) - reached,
            tuple(self._log.problems),
        )

    def _with(self, state: OpState) -> list[ImportResult]:
        return [result for result in self._results if result.state is state]

    def _final_state(self, cancelled: bool, stopped: str | None) -> SessionState:
        if cancelled:
            return SessionState.CANCELLED
        states = {result.state for result in self._results}
        if OpState.DONE in states:
            return SessionState.PARTIAL if stopped or states - {OpState.DONE} else SessionState.DONE
        return SessionState.FAILED

    def _is_cancelled(self) -> bool:
        return self._job.cancelled

    def _source_still_there(self) -> None:
        """Stop when the source folder is gone, or is no longer the folder it was."""
        if self._source is None or self._source_identity is None:
            return
        if _folder_identity(self._source) != self._source_identity:
            raise _Stop(f"{display_path(self._source)} is no longer there; nothing more is copied")

    # --- one item ---

    def _one(self, item: ImportItem) -> None:
        try:
            prepared = self._prepare(item)
            digest = self._hash_source(item, prepared.current)
        except SafetyError as exc:
            self._refused(item, OpState.SKIPPED, exc.code, str(exc))
            if exc.code == "missing":
                self._source_still_there()
            return
        except ActionError as exc:
            self._refused(item, OpState.FAILED, None, str(exc))
            self._source_still_there()
            return
        temp = item.destination.parent / fsops.temp_name()
        new = NewOperation(
            action=OpAction.IMPORT,
            backend=IMPORT,
            src=item.source,
            dst=item.destination,
            signature=prepared.current,
            full_hash=digest,
            detail={
                TARGET_ROOT_ID: prepared.target.id,
                SESSION: self._folder,
                MANIFEST: str(prepared.manifest),
                PLANNED: {TEMP: str(temp)},
            },
        )
        try:
            op = self._log.log_pending(self._session_id, new)
        except ActionError as exc:
            self._add(item, None, OpState.FAILED, message=str(exc))
            return
        self._copy(item, prepared, op, temp, digest)

    def _prepare(self, item: ImportItem) -> _Prepared:
        """Check as late as possible; create the destination's folders. Reads the source only."""
        src, dst = item.source, item.destination
        target = self._target(item)
        check_destination(src, dst, target)
        current = fsops.regular_signature(src)
        if not fsops.unchanged(current, item.signature):
            raise SafetyError(
                f"{display_path(src)} has changed since it was planned", code="changed"
            )
        if dst.parent != target.path:
            fsops.make_dirs_private(dst.parent, target.path, mode=0o777)
        expect_writable(dst.parent)
        if fsops.stat_or_none(dst) is not None:
            raise SafetyError(f"{display_path(dst)} already exists", code="target_exists")
        return _Prepared(target, current, self._manifest(target))

    def _target(self, item: ImportItem) -> Root:
        target = self._roots.get(item.target_root_id)
        if target is None:
            raise SafetyError("the target folder is no longer in the library", code="outside_root")
        return expect_usable_target(target)

    def _manifest(self, root: Root) -> Path:
        path = self._manifests.get(root.id)
        if path is None:
            path = self._manifests[root.id] = manifest.prepare(root, self._folder)
        return path

    def _hash_source(self, item: ImportItem, current: FileSignature) -> bytes:
        """The content of the source now, to log before anything is written."""
        try:
            digest, hashed = fsops.hash_with_signature(item.source, self._is_cancelled)
        except FileChanged as exc:
            raise SafetyError(str(exc), code="changed") from exc
        changed = not fsops.unchanged(hashed, current)
        if changed or (item.full_hash is not None and digest != item.full_hash):
            raise SafetyError(f"{display_path(item.source)} has changed", code="changed")
        return digest

    def _copy(
        self, item: ImportItem, prepared: _Prepared, op: Operation, temp: Path, digest: bytes
    ) -> None:
        try:
            placed = _make_copy(
                item.source, temp, item.destination, prepared.current, digest, self._is_cancelled
            )
        except JobCancelled:
            self._log.settle(op, OpState.FAILED, error="cancelled before the copy was in place")
            self._note_leftover(temp)
            raise
        except fsops.DiskFull as exc:
            self._note_leftover(temp)
            self._failure(item, op, exc, code=DISK_FULL)
            raise _Stop(f"the disk is full: {exc}") from exc
        except MediaSiftError as exc:
            self._note_leftover(temp)
            self._failure(item, op, exc)
            if isinstance(exc, ActionError) or getattr(exc, "code", None) == "missing":
                self._source_still_there()
            return
        target = prepared.target
        settled = self._log.settle(
            op,
            OpState.DONE,
            also=lambda: _indexed(
                index_imported(self._db, target, item.destination, placed, digest)
            ),
        )
        file_id = settled.detail.get(IMPORTED_ID)
        self._add(item, op.id, OpState.DONE, file_id=file_id if isinstance(file_id, int) else None)

    def _note_leftover(self, temp: Path) -> None:
        """A temporary copy that could not be removed is reported, never left silently."""
        with suppress(MediaSiftError):
            if fsops.stat_or_none(temp) is not None:
                self._log.problems.append(
                    f"a temporary copy was left at {display_path(temp)}; it may be deleted"
                )

    # --- logging ---

    def _failure(
        self, item: ImportItem, op: Operation, exc: MediaSiftError, *, code: str | None = None
    ) -> None:
        """Settle an import whose copy did not reach its place."""
        if isinstance(exc, fsops.MisplacedFile):
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(item, op.id, OpState.NEEDS_ATTENTION, message=str(exc), where=exc.path)
        elif isinstance(exc, SafetyError):
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._add(item, op.id, OpState.SKIPPED, code=exc.code, message=str(exc))
        else:
            detail = None if code is None else {CODE: code}
            self._log.settle(op, OpState.FAILED, detail=detail, error=str(exc))
            self._add(item, op.id, OpState.FAILED, code=code, message=str(exc))

    def _refused(self, item: ImportItem, state: OpState, code: str | None, message: str) -> None:
        """Log an item that was refused before anything was logged for it."""
        new = NewOperation(
            action=OpAction.IMPORT,
            backend=IMPORT,
            src=item.source,
            dst=item.destination,
            signature=item.signature,
            detail={TARGET_ROOT_ID: item.target_root_id, CODE: code},
        )
        self._log.log_settled(self._session_id, new, state, message)
        self._add(item, None, state, code=code, message=message)

    def _add(
        self,
        item: ImportItem,
        op_id: int | None,
        state: OpState,
        *,
        file_id: int | None = None,
        code: str | None = None,
        message: str = "",
        where: Path | None = None,
    ) -> None:
        self._results.append(
            ImportResult(item.source, item.destination, state, op_id, file_id, code, message, where)
        )


def _make_copy(
    src: Path,
    temp: Path,
    dst: Path,
    current: FileSignature,
    digest: bytes,
    cancel: Callable[[], bool],
) -> FileSignature:
    """A verified copy under ``temp``, renamed to ``dst`` without replacing anything."""
    copied = fsops.copy_verified(src, temp, current, digest, cancel)
    try:
        return fsops.move_no_replace(temp, dst, copied)
    except SafetyError:
        # Nothing moved: the verified copy is still under its temporary name.
        with suppress(MediaSiftError):
            fsops.drop_own_temp(temp, copied)
        raise


def _folder_identity(folder: Path) -> tuple[int, int] | None:
    """Device and number of a folder, or None when it cannot be reached."""
    try:
        st = os.lstat(fs_path(folder))
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def _indexed(file_id: int | None) -> Mapping[str, Any] | None:
    return None if file_id is None else {IMPORTED_ID: file_id}


# --- the index ------------------------------------------------------------------------


def index_imported(
    db: Database, target: Root, path: Path, signature: FileSignature, full_hash: bytes
) -> int | None:
    """Add an imported file to the index of ``target``, with its full hash. Returns its id.

    Never raises: the file and the log are already right, and the next scan indexes the file
    if this fails (it is then hashed again before the next import can know it).
    """
    media = media_type_for(path.name)
    if media is None:
        return None
    try:
        rel = Path(*fsops.parts_below(path, target.path))
        with db.transaction():
            file_id = FilesRepo(db).add_new(FoundFile(target.id, rel, media, signature))
            value = FeatureValue(
                file_id, FEATURE_FULL, FULL_VERSION, full_hash, signature.size, signature.mtime_ns
            )
            FeaturesRepo(db).put_many([value])
        return file_id
    except (LibraryError, SafetyError) as exc:
        log.warning("the imported file %s was not indexed: %s", display_path(path), exc)
        return None


def forget_imported(db: Database, op: Operation) -> None:
    """The index row of an import that was undone becomes missing, as for any removed file."""
    file_id = op.detail.get(IMPORTED_ID)
    if isinstance(file_id, int) and not isinstance(file_id, bool):
        FilesRepo(db).set_status([file_id], FileStatus.MISSING)


__all__: Sequence[str] = [
    "DISK_FULL",
    "IMPORT",
    "ImportItem",
    "ImportReport",
    "ImportResult",
    "forget_imported",
    "import_files",
    "index_imported",
]
