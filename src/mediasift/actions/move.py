"""Organize: move files to the places a plan chose, one at a time, logged first, undoable.

For every item, as late as possible:

1. The checks of phase 2 that need no keeper: the file is still there, unchanged since the
   scan, a regular file that is not read-only, inside its enabled, writable root with no link
   on the way and not in a quarantine. The destination lies in its enabled, writable root,
   outside any quarantine, and is free. Its folders are created now; after an undo they may
   stay, empty.
2. Same volume: a ``move`` is committed as ``pending``, the file is renamed without replacing
   anything (``fsops.move_no_replace`` verifies the file at the destination), and ``done`` is
   committed together with the index row's new place.
3. Another volume: the source is hashed and a ``copy`` committed as ``pending``. A verified
   copy is made under a temporary name beside the destination (``fsops.copy_verified``) and
   renamed into place without replacing anything; the ``copy`` is ``done``. Then the original
   goes to the quarantine of its own root like any removal (``remove``, pending first, with
   the copy as the file that stays), and its ``done`` moves the index row to the copy. Until
   the copy is in place a failure removes only the temporary copy; the original is never
   deleted.

The index row keeps its id, so features, metadata and decisions follow the file.

A refusal skips the item with its code; nothing moved. Cancelling stops between files, or
inside a copy (whose temporary file is then removed); what was done stays logged and can be
undone. A crash leaves ``pending`` rows and a ``running`` session, which ``recovery.recover``
settles on the next start. Single-threaded on purpose, like the executor.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mediasift.actions import checks, fsops, manifest
from mediasift.actions.backends import QuarantineBackend, base
from mediasift.actions.backends.base import RemovalRequest, RestoredFile, RestoreRequest
from mediasift.actions.checks import VerifiedFile
from mediasift.actions.oplog import (
    CODE,
    COPY_OP,
    MANIFEST,
    PLANNED,
    ROOT_ID,
    SESSION,
    STORED,
    TARGET_ROOT_ID,
    TEMP,
    WHERE,
    OperationLog,
    new_folder_name,
)
from mediasift.core import paths
from mediasift.core.errors import (
    ActionError,
    FileChanged,
    JobCancelled,
    LibraryError,
    MediaSiftError,
    SafetyError,
)
from mediasift.core.paths import display_path
from mediasift.core.types import FileRecord, FileSignature, FileStatus, Root
from mediasift.db.connection import Database
from mediasift.db.files import FileMove, FilesRepo
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    Operation,
    OpState,
    SessionKind,
    SessionState,
)
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

STAGE = "organizing"
MOVE = "move"
"""Backend name of a move on one volume."""
COPY = "copy"
"""Backend name of a verified copy to another volume."""

SameVolume = Callable[[Path, Path], bool]
"""Whether a file can be renamed into a folder. Tests replace it to force the copy path."""


@dataclass(frozen=True, slots=True)
class MoveItem:
    """One file to move: as the index records it, and the free place chosen for it."""

    file: FileRecord
    destination: Path
    target_root_id: int


@dataclass(frozen=True, slots=True)
class MoveResult:
    """What happened to one file. ``code`` says why a skipped file was left alone.

    ``copied`` when it went to another volume. ``where`` is where a file that needs
    attention is.
    """

    file_id: int
    source: Path
    destination: Path
    state: OpState
    operation_id: int | None = None
    copied: bool = False
    code: str | None = None
    message: str = ""
    where: Path | None = None


@dataclass(frozen=True, slots=True)
class MoveReport:
    """The outcome of an organize session. ``session_id`` is None when there was nothing."""

    session_id: int | None
    state: SessionState
    results: tuple[MoveResult, ...] = ()
    problems: tuple[str, ...] = field(default_factory=tuple)

    def with_state(self, state: OpState) -> list[MoveResult]:
        return [result for result in self.results if result.state is state]

    @property
    def done(self) -> list[MoveResult]:
        return self.with_state(OpState.DONE)

    @property
    def skipped(self) -> list[MoveResult]:
        return self.with_state(OpState.SKIPPED)

    @property
    def failed(self) -> list[MoveResult]:
        return self.with_state(OpState.FAILED)

    @property
    def needs_attention(self) -> list[MoveResult]:
        return self.with_state(OpState.NEEDS_ATTENTION)

    @property
    def copied(self) -> list[MoveResult]:
        return [result for result in self.done if result.copied]


def move_files(
    db: Database,
    items: Sequence[MoveItem],
    job: JobContext | None = None,
    *,
    summary: Mapping[str, Any] | None = None,
    same_volume: SameVolume = fsops.on_same_volume,
    quarantine: QuarantineBackend | None = None,
) -> MoveReport:
    """Move the files of a plan. Refuses a library opened for reading.

    ``summary`` goes into the session (the target and the template, for people).
    ``quarantine`` takes the originals of copies; tests give one with hooks.
    """
    if not db.writable:
        raise LibraryError("the library is open for reading only; nothing was moved")
    job = job or JobContext()
    if not items:
        return MoveReport(None, SessionState.DONE)
    run = _Run(db, items, job, summary or {}, same_volume, quarantine or QuarantineBackend())
    return run.run()


@dataclass(frozen=True, slots=True)
class _Prepared:
    root: Root
    target: Root
    current: FileSignature
    copy: bool
    manifest: Path


class _Run:
    def __init__(
        self,
        db: Database,
        items: Sequence[MoveItem],
        job: JobContext,
        summary: Mapping[str, Any],
        same_volume: SameVolume,
        quarantine: QuarantineBackend,
    ) -> None:
        self._db = db
        self._items = items
        self._job = job
        self._same_volume = same_volume
        self._quarantine = quarantine
        self._log = OperationLog(db)
        self._roots = {root.id: root for root in RootsRepo(db).list()}
        self._manifests: dict[int, Path] = {}
        self._results: list[MoveResult] = []
        session = self._log.repo.create_session(
            SessionKind.ORGANIZE, summary={**summary, "items": len(items)}
        )
        self._session_id = session.id
        self._folder = new_folder_name(session.id)
        self._log.repo.set_session_state(
            session.id, SessionState.RUNNING, summary={"folder": self._folder}
        )

    def run(self) -> MoveReport:
        cancelled = False
        with self._job.stage(STAGE, len(self._items)) as stage:
            for item in self._items:
                if self._job.cancelled:
                    cancelled = True
                    break
                try:
                    self._one(item)
                except JobCancelled:
                    cancelled = True
                    break
                stage.advance(current=display_path(item.file.path))
        state = self._final_state(cancelled)
        counts = {s.value: len([r for r in self._results if r.state is s]) for s in OpState}
        copied = len([r for r in self._results if r.copied and r.state is OpState.DONE])
        self._log.repo.set_session_state(
            self._session_id, state, summary={"counts": counts, "copied": copied}
        )
        return MoveReport(self._session_id, state, tuple(self._results), tuple(self._log.problems))

    def _final_state(self, cancelled: bool) -> SessionState:
        if cancelled:
            return SessionState.CANCELLED
        states = {result.state for result in self._results}
        if states <= {OpState.DONE}:
            return SessionState.DONE
        if OpState.DONE in states:
            return SessionState.PARTIAL
        return SessionState.FAILED

    def _is_cancelled(self) -> bool:
        return self._job.cancelled

    # --- one item ---

    def _one(self, item: MoveItem) -> None:
        try:
            prepared = self._prepare(item)
        except SafetyError as exc:
            self._refused(item, OpState.SKIPPED, exc.code, str(exc))
            return
        except ActionError as exc:
            self._refused(item, OpState.FAILED, None, str(exc))
            return
        if prepared.copy:
            self._copy(item, prepared)
        else:
            self._rename(item, prepared)

    def _prepare(self, item: MoveItem) -> _Prepared:
        """Check as late as possible; create the destination's folders."""
        record, dst = item.file, item.destination
        root, current = checks.check_location(record, self._roots)
        expect_recorded(record, current)
        target = self._target(item)
        check_destination(record.path, dst, target)
        if dst.parent != target.path:
            fsops.make_dirs_private(dst.parent, target.path, mode=0o777)
        expect_writable(dst.parent)
        if fsops.stat_or_none(dst) is not None:
            raise SafetyError(f"{display_path(dst)} already exists", code="target_exists")
        copy = not self._same_volume(record.path, dst.parent)
        if copy:
            self._quarantine.check(record.path, root)
        return _Prepared(root, target, current, copy, self._manifest(root))

    def _target(self, item: MoveItem) -> Root:
        target = self._roots.get(item.target_root_id)
        if target is None:
            raise SafetyError("the target folder is no longer in the library", code="outside_root")
        return expect_usable_target(target)

    def _manifest(self, root: Root) -> Path:
        path = self._manifests.get(root.id)
        if path is None:
            path = self._manifests[root.id] = manifest.prepare(root, self._folder)
        return path

    def _detail(self, prepared: _Prepared) -> dict[str, Any]:
        return {
            ROOT_ID: prepared.root.id,
            TARGET_ROOT_ID: prepared.target.id,
            SESSION: self._folder,
            MANIFEST: str(prepared.manifest),
        }

    # --- on the same volume ---

    def _rename(self, item: MoveItem, prepared: _Prepared) -> None:
        src, dst = item.file.path, item.destination
        new = NewOperation(
            action=OpAction.MOVE,
            backend=MOVE,
            src=src,
            dst=dst,
            file_id=item.file.id,
            signature=prepared.current,
            detail=self._detail(prepared),
        )
        op = self._pending(item, new)
        if op is None:
            return
        try:
            moved = fsops.move_no_replace(src, dst, prepared.current)
        except MediaSiftError as exc:
            self._failure(item, op, exc)
            return
        self._log.settle(
            op, OpState.DONE, also=lambda: place_index_row(self._db, item.file.id, dst, moved)
        )
        self._add(item, op.id, OpState.DONE)

    # --- to another volume ---

    def _copy(self, item: MoveItem, prepared: _Prepared) -> None:
        src, dst = item.file.path, item.destination
        try:
            digest = self._hash_source(src, prepared.current)
        except SafetyError as exc:
            self._refused(item, OpState.SKIPPED, exc.code, str(exc))
            return
        except ActionError as exc:
            self._refused(item, OpState.FAILED, None, str(exc))
            return
        temp = dst.parent / fsops.temp_name()
        new = NewOperation(
            action=OpAction.COPY,
            backend=COPY,
            src=src,
            dst=dst,
            file_id=item.file.id,
            signature=prepared.current,
            full_hash=digest,
            detail={**self._detail(prepared), PLANNED: {TEMP: str(temp)}},
        )
        op = self._pending(item, new)
        if op is None:
            return
        try:
            placed = self._make_copy(src, temp, dst, prepared.current, digest)
        except JobCancelled:
            self._log.settle(op, OpState.FAILED, error="cancelled before the copy was in place")
            self._note_leftover(temp)
            raise
        except MediaSiftError as exc:
            self._note_leftover(temp)
            self._failure(item, op, exc)
            return
        copy_op = self._log.settle(op, OpState.DONE)
        self._quarantine_original(item, prepared, copy_op, VerifiedFile(dst, placed, digest))

    def _hash_source(self, src: Path, current: FileSignature) -> bytes:
        """The content of the source now, to log before anything is written."""
        try:
            digest, hashed = fsops.hash_with_signature(src, self._is_cancelled)
        except FileChanged as exc:
            raise SafetyError(str(exc), code="changed") from exc
        if not fsops.unchanged(hashed, current):
            raise SafetyError(f"{display_path(src)} has changed", code="changed")
        return digest

    def _make_copy(
        self, src: Path, temp: Path, dst: Path, current: FileSignature, digest: bytes
    ) -> FileSignature:
        copied = fsops.copy_verified(src, temp, current, digest, self._is_cancelled)
        try:
            return fsops.move_no_replace(temp, dst, copied)
        except SafetyError:
            # Nothing moved: the verified copy is still under its temporary name.
            with suppress(MediaSiftError):
                fsops.drop_own_temp(temp, copied)
            raise

    def _note_leftover(self, temp: Path) -> None:
        """A temporary copy that could not be removed is reported, never left silently."""
        with suppress(MediaSiftError):
            if fsops.stat_or_none(temp) is not None:
                self._log.problems.append(
                    f"a temporary copy was left at {display_path(temp)}; it may be deleted"
                )

    def _quarantine_original(
        self, item: MoveItem, prepared: _Prepared, copy_op: Operation, copy: VerifiedFile
    ) -> None:
        """The copy is in place: the original goes to the quarantine of its own root."""
        src = item.file.path
        try:
            planned = self._quarantine.plan_destination(src, prepared.root, self._folder)
        except MediaSiftError as exc:
            self._both_stay(item, copy_op.id, OpState.FAILED, None, exc)
            return
        new = NewOperation(
            action=OpAction.REMOVE,
            backend=self._quarantine.name,
            src=src,
            dst=planned.dst,
            file_id=item.file.id,
            signature=prepared.current,
            full_hash=copy.full_hash,
            keeper_path=copy.path,
            detail={
                ROOT_ID: prepared.root.id,
                SESSION: self._folder,
                PLANNED: dict(planned.detail),
                MANIFEST: str(prepared.manifest),
                COPY_OP: copy_op.id,
            },
        )
        try:
            op = self._log.log_pending(self._session_id, new)
        except ActionError as exc:
            self._both_stay(item, copy_op.id, OpState.FAILED, None, exc)
            return
        try:
            stored = self._quarantine.remove(RemovalRequest(planned, prepared.current, copy))
        except fsops.MisplacedFile as exc:
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._both_stay(item, op.id, OpState.NEEDS_ATTENTION, None, exc, where=exc.path)
            return
        except SafetyError as exc:
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._both_stay(item, op.id, OpState.FAILED, exc.code, exc)
            return
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._both_stay(item, op.id, OpState.FAILED, None, exc)
            return
        self._log.settle(
            op,
            OpState.DONE,
            dst=stored.dst,
            detail={STORED: dict(stored.detail)},
            also=lambda: place_index_row(self._db, item.file.id, copy.path, copy.signature),
        )
        self._add(item, op.id, OpState.DONE, copied=True)

    def _both_stay(
        self,
        item: MoveItem,
        op_id: int,
        state: OpState,
        code: str | None,
        exc: MediaSiftError,
        *,
        where: Path | None = None,
    ) -> None:
        message = (
            f"copied to {display_path(item.destination)}, but the original could not go to "
            f"the quarantine, so both are there now: {exc}"
        )
        self._add(item, op_id, state, code=code, message=message, copied=True, where=where)

    # --- logging ---

    def _pending(self, item: MoveItem, new: NewOperation) -> Operation | None:
        try:
            return self._log.log_pending(self._session_id, new)
        except ActionError as exc:
            self._add(item, None, OpState.FAILED, message=str(exc))
            return None

    def _failure(self, item: MoveItem, op: Operation, exc: MediaSiftError) -> None:
        """Settle an operation whose file did not reach its destination."""
        if isinstance(exc, fsops.MisplacedFile):
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(item, op.id, OpState.NEEDS_ATTENTION, message=str(exc), where=exc.path)
        elif isinstance(exc, SafetyError):
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._add(item, op.id, OpState.SKIPPED, code=exc.code, message=str(exc))
        else:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(item, op.id, OpState.FAILED, message=str(exc))

    def _refused(self, item: MoveItem, state: OpState, code: str | None, message: str) -> None:
        """Log an item that was refused before anything was logged for it."""
        new = NewOperation(
            action=OpAction.MOVE,
            backend=MOVE,
            src=item.file.path,
            dst=item.destination,
            file_id=item.file.id,
            signature=item.file.signature,
            detail={
                ROOT_ID: item.file.root_id,
                TARGET_ROOT_ID: item.target_root_id,
                CODE: code,
            },
        )
        self._log.log_settled(self._session_id, new, state, message)
        self._add(item, None, state, code=code, message=message)

    def _add(
        self,
        item: MoveItem,
        op_id: int | None,
        state: OpState,
        *,
        code: str | None = None,
        message: str = "",
        copied: bool = False,
        where: Path | None = None,
    ) -> None:
        self._results.append(
            MoveResult(
                item.file.id,
                item.file.path,
                item.destination,
                state,
                op_id,
                copied,
                code,
                message,
                where,
            )
        )


# --- checks ---------------------------------------------------------------------------


def expect_recorded(record: FileRecord, current: FileSignature) -> None:
    """The file must be the one the scan recorded, with the same size and time."""
    recorded = record.signature
    same_identity = not recorded.inode or current.same_file(recorded)
    if not (same_identity and current.same_content_state(recorded)):
        raise SafetyError(
            f"{display_path(record.path)} has changed since it was scanned", code="changed"
        )


def expect_usable_target(target: Root) -> Root:
    """Files go only into an enabled root that may be changed."""
    if not target.enabled:
        raise SafetyError(f"{display_path(target.path)} is disabled", code="root_disabled")
    if target.read_only:
        raise SafetyError(f"{display_path(target.path)} is read-only", code="target_read_only")
    return target


def check_destination(src: Path, dst: Path, target: Root) -> None:
    """The destination is below its root as written, outside any quarantine, not the source."""
    fsops.parts_below(dst, target.path)
    if checks.in_quarantine(dst):
        raise SafetyError(f"{display_path(dst)} is in a quarantine folder", code="in_quarantine")
    if src == dst or paths.same_location(src, dst):
        raise SafetyError(f"{display_path(src)} is already in its place", code="in_place")


def expect_writable(folder: Path) -> None:
    """Refuse a folder that may not be written to.

    On Windows the read-only attribute of a folder means something else; its rights show
    when renaming.
    """
    if sys.platform != "win32" and not os.access(folder, os.W_OK | os.X_OK):
        raise SafetyError(f"{display_path(folder)} may not be written to", code="target_read_only")


# --- undo -----------------------------------------------------------------------------


def return_moved(request: RestoreRequest, target: Root) -> RestoredFile:
    """Move an organized file back to where it was, or beside it, never overwriting.

    ``request.stored`` is where organizing put it, in ``target``. Refuses (``stored_missing``,
    ``stored_changed``) when that is no longer the file that was moved; see
    ``base.restore_file``.
    """
    stored = request.stored.dst
    try:
        expect_usable_target(target)
        fsops.parts_below(stored, target.path)
        fsops.refuse_links(stored, target.path)
    except SafetyError as exc:
        code = "stored_missing" if exc.code == "missing" else exc.code
        raise SafetyError(str(exc), code=code) from exc
    return base.restore_file(stored, request)


# --- the index ------------------------------------------------------------------------


def place_index_row(
    db: Database, file_id: int | None, path: Path, signature: FileSignature
) -> None:
    """Give a file's index row the place ``path``, keeping its id.

    ``path`` must lie in a root of the library. Another row still recorded as present at that
    place is stale (the place was free on disk), so it is marked missing and then forgotten,
    as a scan would. Never raises: the index catches up with the next scan, while the log
    and the file are already right.
    """
    if file_id is None:
        return
    try:
        with db.transaction():
            root = _root_holding(db, path)
            files = FilesRepo(db)
            if root is None or file_id not in files.get_many([file_id]):
                return
            rel = Path(*fsops.parts_below(path, root.path))
            holder = files.find_by_paths(root.id, [rel]).get(str(rel))
            if holder is not None and holder.id != file_id:
                files.set_status([holder.id], FileStatus.MISSING)
            files.move(FileMove(file_id, root.id, rel, signature), None)
    except (LibraryError, SafetyError) as exc:
        log.warning("the index row of file %d was not moved to %s: %s", file_id, path, exc)


def _root_holding(db: Database, path: Path) -> Root | None:
    """The root ``path`` lies in, as written."""
    for root in RootsRepo(db).list():
        try:
            fsops.parts_below(path, root.path)
        except SafetyError:
            continue
        return root
    return None


__all__: Sequence[str] = [
    "COPY",
    "MOVE",
    "MoveItem",
    "MoveReport",
    "MoveResult",
    "SameVolume",
    "move_files",
    "place_index_row",
    "return_moved",
]
