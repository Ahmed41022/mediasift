"""Undo a removal, organize, import or tag session: newest first, never overwriting or deleting.

Undo is a session of its own, logged ahead like every other move and linked to what it undoes
by ``detail.undo_of``. An undone operation becomes ``undone``; what could not be undone stays
``done``, so running undo on the same session again continues with what is left.

* A removal (``remove``): the file comes back from where its backend put it, with a
  ``restore`` operation.
* An organized file (``move``): it is moved back to where it was, also with a ``restore``.
* A copy to another volume (``copy``): once its original is back from the quarantine (that
  removal is newer, so it is undone first), the copy goes to the quarantine of its own root,
  with a ``remove`` whose kept file is the original, hashed again. While the original is not
  back, the copy stays.
* An imported file (``import``): it goes to the quarantine of its root, with a ``remove``,
  once it is checked to hold what was copied (a changed one needs attention). The source it
  came from is neither needed nor touched; its index row becomes missing.
* Fixed tags (``retag``): the file with the fixed tags goes to the quarantine and the original
  comes back to its place, byte for byte, with one ``restore`` for both moves. Both files are
  checked first, and when either is not what was logged nothing moves. A file that was
  organized after its tags were fixed is refused (``moved_since``): undo that session first.

Whatever comes back:

* The original place is taken: the file comes back beside it as ``name (restored N).ext``.
* Its folder is gone: it is created again. Folders that organizing created may stay, empty.
* The stored file is gone or changed: reported (``needs_attention``), not touched, the rest
  continues.
* Undoing an undo is refused: run the removal or the organizing again instead.

The index row of a removed file becomes ``present`` again, at its new place if it was renamed,
unless the index has moved on (a rescan gave that row to another file meanwhile); then the next
scan finds the restored file. The row of an organized file goes back with it, keeping its id;
so does the row of a file whose tags were fixed, with the original's size and hash.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from mediasift.actions import fsops, manifest
from mediasift.actions.backends import BACKENDS, RemovalBackend
from mediasift.actions.backends.base import (
    PlannedRemoval,
    RemovalRequest,
    RestoredFile,
    RestoreRequest,
    StoredFile,
)
from mediasift.actions.backends.quarantine import make_quarantine_folder
from mediasift.actions.checks import VerifiedFile
from mediasift.actions.importing import forget_imported
from mediasift.actions.move import place_index_row, return_moved
from mediasift.actions.oplog import (
    AWAY,
    CODE,
    COPY_OP,
    MANIFEST,
    PLANNED,
    RENAMED,
    ROOT_ID,
    SESSION,
    STORED,
    TAGGED,
    TAGGED_HASH,
    TARGET_ROOT_ID,
    UNDO_OF,
    WHERE,
    OperationLog,
    number_in,
    root_id_of,
    stored_file,
    tagged_file,
)
from mediasift.actions.plan import BackendFactory
from mediasift.actions.retag import Swap, carry_out, index_new_content, prepare_undo, read_metadata
from mediasift.core.errors import (
    ActionError,
    FileChanged,
    JobCancelled,
    LibraryError,
    MediaSiftError,
    SafetyError,
)
from mediasift.core.paths import display_path
from mediasift.core.types import FileSignature, FileStatus, Root
from mediasift.db.connection import Database
from mediasift.db.files import FileMove, FilesRepo
from mediasift.db.oplog import (
    UNDOABLE_ACTIONS,
    UNDOABLE_KINDS,
    NewOperation,
    OpAction,
    Operation,
    OpLogRepo,
    OpSession,
    OpState,
    SessionKind,
    SessionState,
)
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

STAGE = "restoring"
QUARANTINE = "quarantine"

# The stored file is not what was removed: a person has to look.
_ATTENTION_CODES = {"stored_missing", "stored_changed"}

# The original of a copy is not (yet) where it can stay instead of the copy.
_ORIGINAL_CODES = {"missing": "original_missing"}


@dataclass(frozen=True, slots=True)
class UndoResult:
    """What happened to one removed or organized file.

    ``removal_id`` is the operation undone. For a copy to another volume, ``original`` is the
    copy's place and ``restored`` the place in the quarantine it went to.
    """

    removal_id: int
    file_id: int | None
    original: Path
    state: OpState
    operation_id: int | None = None
    restored: Path | None = None
    renamed: bool = False
    code: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class UndoReport:
    """The outcome of an undo session."""

    session_id: int
    undone_session: int
    state: SessionState
    results: tuple[UndoResult, ...] = ()
    problems: tuple[str, ...] = field(default_factory=tuple)

    def with_state(self, state: OpState) -> list[UndoResult]:
        return [result for result in self.results if result.state is state]

    @property
    def restored(self) -> list[UndoResult]:
        return self.with_state(OpState.DONE)

    @property
    def renamed(self) -> list[UndoResult]:
        return [result for result in self.restored if result.renamed]

    @property
    def needs_attention(self) -> list[UndoResult]:
        return self.with_state(OpState.NEEDS_ATTENTION)


def undo(
    db: Database,
    session_id: int | None = None,
    job: JobContext | None = None,
    *,
    backends: BackendFactory = BACKENDS.get,
) -> UndoReport:
    """Undo a session that changed files; the latest one with anything left by default.

    Raises ``SafetyError`` with code ``nothing_to_undo``, ``undo_of_undo`` or ``pending`` (a
    crash was not recovered yet), and ``LibraryError`` for a library opened for reading.
    """
    if not db.writable:
        raise LibraryError("the library is open for reading only; nothing was restored")
    job = job or JobContext()
    oplog = OperationLog(db)
    if oplog.repo.pending():
        raise SafetyError(
            "an earlier action was interrupted; open the library for writing to recover it first",
            code="pending",
        )
    session = _session_to_undo(oplog.repo, session_id)
    operations = oplog.repo.operations(session.id)
    todo = [
        op
        for op in reversed(operations)
        if op.action in UNDOABLE_ACTIONS and op.state is OpState.DONE
    ]
    if not todo:
        raise SafetyError(f"session {session.id} has nothing left to undo", code="nothing_to_undo")
    return _Undo(db, oplog, session, job, backends, operations).run(todo)


def undo_operations(
    db: Database,
    session_id: int,
    operation_ids: list[int],
    *,
    backends: BackendFactory = BACKENDS.get,
) -> UndoReport:
    """Undo these done removals of a session, in the order given, as an undo session of its own.

    For the executor, which takes back the first half of a Live Photo when the second could
    not be removed. It is :func:`undo` limited to chosen operations: the same code restores
    each file, so every restore is logged ahead in an undo session linked by ``undo_of``,
    recovered after a crash like any undo, and never overwrites (a taken place gives
    ``name (restored N).ext``). It is never cancelled, so a cancel cannot leave a pair half
    taken back. Operations that are not done removals of this session are left out. The
    removal session's state is the caller's to set.
    """
    oplog = OperationLog(db)
    session = oplog.repo.get_session(session_id)
    operations = oplog.repo.operations(session.id)
    wanted = set(operation_ids)
    by_id = {op.id: op for op in operations if op.id in wanted}
    todo = [by_id[op_id] for op_id in operation_ids if op_id in by_id]
    todo = [op for op in todo if op.action is OpAction.REMOVE and op.state is OpState.DONE]
    return _Undo(db, oplog, session, JobContext(), backends, operations).run(todo)


def _session_to_undo(repo: OpLogRepo, session_id: int | None) -> OpSession:
    if session_id is None:
        found = repo.latest_undoable()
        if found is None:
            raise SafetyError("there is nothing to undo", code="nothing_to_undo")
        return found
    session = repo.get_session(session_id)
    if session.kind not in UNDOABLE_KINDS:
        raise SafetyError(
            f"session {session_id} is an undo, which cannot be undone; apply the decisions "
            "or organize again instead",
            code="undo_of_undo",
        )
    return session


class _Undo:
    def __init__(
        self,
        db: Database,
        oplog: OperationLog,
        session: OpSession,
        job: JobContext,
        backends: BackendFactory,
        operations: list[Operation],
    ) -> None:
        self._db = db
        self._log = oplog
        self._target = session
        self._job = job
        self._backends = backends
        self._operations = operations
        self._roots = {root.id: root for root in RootsRepo(db).list()}
        self._results: list[UndoResult] = []
        self._session_id = oplog.repo.create_session(
            SessionKind.UNDO, summary={"undo_of": session.id}
        ).id

    def run(self, todo: list[Operation]) -> UndoReport:
        cancelled = False
        with self._job.stage(STAGE, len(todo)) as stage:
            for op in todo:
                if self._job.cancelled:
                    cancelled = True
                    break
                try:
                    self._one(op)
                except JobCancelled:
                    cancelled = True
                    break
                stage.advance(current=display_path(op.src))
        state = self._final_state(cancelled)
        counts = {s.value: len(self._log_results(s)) for s in OpState}
        self._log.repo.set_session_state(self._session_id, state, summary={"counts": counts})
        refresh_removal_session(self._log.repo, self._target.id)
        return UndoReport(
            self._session_id,
            self._target.id,
            state,
            tuple(self._results),
            tuple(self._log.problems),
        )

    def _log_results(self, state: OpState) -> list[UndoResult]:
        return [result for result in self._results if result.state is state]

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

    def _one(self, op: Operation) -> None:
        if op.action is OpAction.MOVE:
            self._move_back(op)
        elif op.action is OpAction.COPY:
            self._take_back_copy(op)
        elif op.action is OpAction.IMPORT:
            self._take_back_import(op)
        elif op.action is OpAction.RETAG:
            self._take_back_tags(op)
        else:
            self._restore_removal(op)

    # --- removals ---

    def _restore_removal(self, removal: Operation) -> None:
        root = self._roots.get(root_id_of(removal) or 0)
        new = _restore_operation(removal, root)
        if root is None or removal.signature is None or new.dst is None:
            self._outside(removal, new)
            return
        try:
            backend = self._backends(removal.backend)
        except MediaSiftError as exc:
            self._log.log_settled(self._session_id, new, OpState.FAILED, str(exc))
            self._add(removal, None, OpState.FAILED, message=str(exc))
            return
        op = self._log.log_pending(self._session_id, new, strict=False)
        request = RestoreRequest(
            stored_file(removal),
            removal.src,
            root,
            removal.signature,
            removal.full_hash,
            self._is_cancelled,
        )
        self._restore(removal, op, lambda: backend.restore(request), root)

    # --- organized files ---

    def _move_back(self, move: Operation) -> None:
        root = self._roots.get(root_id_of(move) or 0)
        target = self._roots.get(number_in(move, TARGET_ROOT_ID) or 0)
        new = _restore_operation(move, root)
        if root is None or target is None or move.signature is None or move.dst is None:
            self._outside(move, new)
            return
        op = self._log.log_pending(self._session_id, new, strict=False)
        request = RestoreRequest(
            StoredFile(move.dst),
            move.src,
            root,
            move.signature,
            move.full_hash,
            self._is_cancelled,
        )
        self._restore(move, op, lambda: return_moved(request, target), root)

    def _take_back_copy(self, copy: Operation) -> None:
        """Send a copy to the quarantine of its root, keeping the original that came back."""
        new = NewOperation(
            action=OpAction.REMOVE,
            backend=QUARANTINE,
            src=copy.dst or copy.src,
            signature=copy.signature,
            full_hash=copy.full_hash,
            detail={UNDO_OF: copy.id, ROOT_ID: number_in(copy, TARGET_ROOT_ID)},
        )
        try:
            backend = self._backends(QUARANTINE)
            request, manifest_path = self._copy_removal(copy, backend)
        except SafetyError as exc:
            state = OpState.NEEDS_ATTENTION if exc.code in _ATTENTION_CODES else OpState.SKIPPED
            message = f"{exc}; the copy stays where it is"
            new = replace(new, detail={**new.detail, CODE: exc.code})
            self._log.log_settled(self._session_id, new, state, message)
            self._add(copy, None, state, code=exc.code, message=message, original=new.src)
            return
        except ActionError as exc:
            self._log.log_settled(self._session_id, new, OpState.FAILED, str(exc))
            self._add(copy, None, OpState.FAILED, message=str(exc), original=new.src)
            return
        planned = request.planned
        pending = NewOperation(
            action=OpAction.REMOVE,
            backend=backend.name,
            src=planned.src,
            dst=planned.dst,
            signature=request.expected,
            full_hash=copy.full_hash,
            keeper_path=request.keeper.path,
            detail={
                **new.detail,
                SESSION: planned.session,
                PLANNED: dict(planned.detail),
                MANIFEST: str(manifest_path),
            },
        )
        try:
            # Strict like any removal: without its manifest line, the copy does not move.
            op = self._log.log_pending(self._session_id, pending)
        except ActionError as exc:
            self._add(copy, None, OpState.FAILED, message=str(exc), original=new.src)
            return
        self._remove_copy(copy, op, backend, request)

    def _copy_removal(
        self, copy: Operation, backend: RemovalBackend
    ) -> tuple[RemovalRequest, Path]:
        """Check the copy and the original right before the copy goes. Changes nothing."""
        target = self._roots.get(number_in(copy, TARGET_ROOT_ID) or 0)
        session = copy.detail.get(SESSION)
        if target is None or copy.dst is None or copy.full_hash is None or copy.signature is None:
            raise SafetyError(
                f"the folder of {display_path(copy.dst or copy.src)} is no longer in the library",
                code="outside_root",
            )
        if not isinstance(session, str):
            raise ActionError(f"operation {copy.id} does not name its session folder")
        current = _verify_copy(copy.dst, copy, self._is_cancelled)
        original = _verify_original(self._original_of(copy), copy, self._is_cancelled)
        backend.check(copy.dst, target)
        manifest_path = manifest.prepare(target, session)
        planned = backend.plan_destination(copy.dst, target, session)
        return RemovalRequest(planned, current, original), manifest_path

    def _original_of(self, copy: Operation) -> Path:
        """Where the original of a copy is now, if it is out of the quarantine."""
        pair = next(
            (
                op
                for op in self._operations
                if op.action is OpAction.REMOVE and number_in(op, COPY_OP) == copy.id
            ),
            None,
        )
        if pair is None:
            return copy.src
        state = self._log.repo.get_operation(pair.id).state
        if state in (OpState.FAILED, OpState.SKIPPED):
            return copy.src
        if state is OpState.UNDONE:
            for restore in reversed(self._log.repo.undoing(pair.id)):
                done = restore.action is OpAction.RESTORE and restore.state is OpState.DONE
                if done and restore.dst is not None:
                    return restore.dst
        raise SafetyError(
            f"the original of {display_path(copy.dst or copy.src)} is not back at "
            f"{display_path(copy.src)}",
            code="original_not_back",
        )

    def _remove_copy(
        self, copy: Operation, op: Operation, backend: RemovalBackend, request: RemovalRequest
    ) -> None:
        try:
            stored = backend.remove(request)
        except fsops.MisplacedFile as exc:
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(copy, op.id, OpState.NEEDS_ATTENTION, message=str(exc), original=op.src)
            return
        except SafetyError as exc:
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._add(
                copy, op.id, OpState.SKIPPED, code=exc.code, message=str(exc), original=op.src
            )
            return
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(copy, op.id, OpState.FAILED, message=str(exc), original=op.src)
            return

        def mark() -> None:
            self._log.repo.finish_operation(copy.id, OpState.UNDONE)

        self._log.settle(
            op, OpState.DONE, dst=stored.dst, detail={STORED: dict(stored.detail)}, also=mark
        )
        self._log.note(self._log.repo.get_operation(copy.id), OpState.UNDONE)
        self._add(
            copy,
            op.id,
            OpState.DONE,
            restored=stored.dst,
            message=f"the copy went to {display_path(stored.dst)}",
            original=op.src,
        )

    # --- imported files ---

    def _take_back_import(self, imported: Operation) -> None:
        """Send an imported file to the quarantine of its root. The source is not looked at."""
        new = NewOperation(
            action=OpAction.REMOVE,
            backend=QUARANTINE,
            src=imported.dst or imported.src,
            signature=imported.signature,
            full_hash=imported.full_hash,
            detail={UNDO_OF: imported.id, ROOT_ID: number_in(imported, TARGET_ROOT_ID)},
        )
        try:
            planned, current, manifest_path = self._import_removal(imported)
        except SafetyError as exc:
            state = OpState.NEEDS_ATTENTION if exc.code in _ATTENTION_CODES else OpState.SKIPPED
            message = f"{exc}; the imported file stays where it is"
            new = replace(new, detail={**new.detail, CODE: exc.code})
            self._log.log_settled(self._session_id, new, state, message)
            self._add(imported, None, state, code=exc.code, message=message, original=new.src)
            return
        except ActionError as exc:
            self._log.log_settled(self._session_id, new, OpState.FAILED, str(exc))
            self._add(imported, None, OpState.FAILED, message=str(exc), original=new.src)
            return
        pending = replace(
            new,
            dst=planned.dst,
            signature=current,
            detail={
                **new.detail,
                SESSION: planned.session,
                PLANNED: dict(planned.detail),
                MANIFEST: str(manifest_path),
            },
        )
        try:
            # Strict like any removal: without its manifest line, the file does not move.
            op = self._log.log_pending(self._session_id, pending)
        except ActionError as exc:
            self._add(imported, None, OpState.FAILED, message=str(exc), original=new.src)
            return
        self._remove_imported(imported, op, planned, current)

    def _import_removal(self, imported: Operation) -> tuple[PlannedRemoval, FileSignature, Path]:
        """Check the imported file right before it goes. Changes nothing."""
        target = self._roots.get(number_in(imported, TARGET_ROOT_ID) or 0)
        session = imported.detail.get(SESSION)
        if target is None or imported.dst is None or imported.full_hash is None:
            shown = display_path(imported.dst or imported.src)
            raise SafetyError(
                f"the folder of {shown} is no longer in the library", code="outside_root"
            )
        if not isinstance(session, str):
            raise ActionError(f"operation {imported.id} does not name its session folder")
        current = _verify_copy(imported.dst, imported, self._is_cancelled)
        backend = self._backends(QUARANTINE)
        backend.check(imported.dst, target)
        manifest_path = manifest.prepare(target, session)
        return backend.plan_destination(imported.dst, target, session), current, manifest_path

    def _remove_imported(
        self, imported: Operation, op: Operation, planned: PlannedRemoval, current: FileSignature
    ) -> None:
        """Move the imported file into the quarantine.

        No file is kept instead of it, so there is no keeper to confirm: the file was new to
        the library, and the quarantine keeps it.
        """
        try:
            make_quarantine_folder(planned)
            fsops.move_no_replace(planned.src, planned.dst, current)
        except fsops.MisplacedFile as exc:
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(imported, op.id, OpState.NEEDS_ATTENTION, message=str(exc), original=op.src)
            return
        except SafetyError as exc:
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._add(
                imported, op.id, OpState.SKIPPED, code=exc.code, message=str(exc), original=op.src
            )
            return
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(imported, op.id, OpState.FAILED, message=str(exc), original=op.src)
            return

        def mark() -> None:
            self._log.repo.finish_operation(imported.id, OpState.UNDONE)
            forget_imported(self._db, imported)

        self._log.settle(op, OpState.DONE, dst=planned.dst, also=mark)
        self._log.note(self._log.repo.get_operation(imported.id), OpState.UNDONE)
        self._add(
            imported,
            op.id,
            OpState.DONE,
            restored=planned.dst,
            message=f"the imported file went to {display_path(planned.dst)}",
            original=op.src,
        )

    # --- fixed tags ---

    def _take_back_tags(self, retag: Operation) -> None:
        """The file with the fixed tags goes to the quarantine, the original to its place."""
        root = self._roots.get(root_id_of(retag) or 0)
        new = _restore_operation(retag, root)
        if root is None:
            self._outside(retag, new)
            return
        try:
            swap, planned = prepare_undo(self._db, retag, root, self._is_cancelled)
            make_quarantine_folder(planned)
        except SafetyError as exc:
            state = OpState.NEEDS_ATTENTION if exc.code in _ATTENTION_CODES else OpState.SKIPPED
            new = replace(new, detail={**new.detail, CODE: exc.code})
            message = f"{exc}; nothing was moved"
            self._log.log_settled(self._session_id, new, state, message)
            self._add(retag, None, state, code=exc.code, message=message)
            return
        except ActionError as exc:
            self._log.log_settled(self._session_id, new, OpState.FAILED, str(exc))
            self._add(retag, None, OpState.FAILED, message=str(exc))
            return
        places = {AWAY: str(swap.away), TAGGED_HASH: swap.outgoing_hash.hex()}
        detail = {**new.detail, PLANNED: places, TAGGED: tagged_file(swap.outgoing)}
        op = self._log.log_pending(self._session_id, replace(new, detail=detail), strict=False)
        self._swap_back(retag, op, swap)

    def _swap_back(self, retag: Operation, op: Operation, swap: Swap) -> None:
        try:
            placed = carry_out(swap)
        except fsops.MisplacedFile as exc:
            state = OpState.NEEDS_ATTENTION
            self._log.settle(op, state, detail={WHERE: str(exc.path)}, error=str(exc))
            self._add(retag, op.id, state, message=str(exc))
            return
        except SafetyError as exc:
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._add(retag, op.id, OpState.SKIPPED, code=exc.code, message=str(exc))
            return
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(retag, op.id, OpState.FAILED, message=str(exc))
            return
        metadata = read_metadata(swap.place)

        def mark() -> None:
            self._log.repo.finish_operation(retag.id, OpState.UNDONE)
            index_new_content(
                self._db, retag.file_id, swap.place, placed, swap.incoming_hash, metadata
            )

        self._log.settle(op, OpState.DONE, also=mark)
        self._log.note(self._log.repo.get_operation(retag.id), OpState.UNDONE)
        message = f"the file with the fixed tags went to {display_path(swap.away)}"
        self._add(retag, op.id, OpState.DONE, restored=swap.place, message=message)

    # --- shared ---

    def _outside(self, undone: Operation, new: NewOperation) -> None:
        message = f"the folder of {display_path(undone.src)} is no longer in the library"
        self._log.log_settled(self._session_id, new, OpState.SKIPPED, message)
        self._add(undone, None, OpState.SKIPPED, code="outside_root", message=message)

    def _restore(
        self,
        undone: Operation,
        op: Operation,
        bring_back: Callable[[], RestoredFile],
        root: Root,
    ) -> None:
        try:
            restored = bring_back()
        except fsops.MisplacedFile as exc:
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(undone, op.id, OpState.NEEDS_ATTENTION, message=str(exc))
        except SafetyError as exc:
            state = OpState.NEEDS_ATTENTION if exc.code in _ATTENTION_CODES else OpState.SKIPPED
            self._log.settle(op, state, detail={CODE: exc.code}, error=str(exc))
            self._add(undone, op.id, state, code=exc.code, message=str(exc))
        except JobCancelled:
            self._log.settle(op, OpState.FAILED, error="cancelled before the file was restored")
            raise
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(undone, op.id, OpState.FAILED, message=str(exc))
        else:
            self._restored(undone, op, restored, root)

    def _restored(
        self, undone: Operation, op: Operation, restored: RestoredFile, root: Root
    ) -> None:
        def mark() -> None:
            self._log.repo.finish_operation(undone.id, OpState.UNDONE)
            index_after_restore(self._db, undone, restored.path, root)

        self._log.settle(
            op, OpState.DONE, dst=restored.path, detail={RENAMED: restored.renamed}, also=mark
        )
        self._log.note(self._log.repo.get_operation(undone.id), OpState.UNDONE)
        if restored.renamed:
            log.info("%s came back as %s", display_path(undone.src), display_path(restored.path))
        self._add(undone, op.id, OpState.DONE, restored=restored.path, renamed=restored.renamed)

    def _add(
        self,
        undone: Operation,
        op_id: int | None,
        state: OpState,
        *,
        restored: Path | None = None,
        renamed: bool = False,
        code: str | None = None,
        message: str = "",
        original: Path | None = None,
    ) -> None:
        self._results.append(
            UndoResult(
                undone.id,
                undone.file_id,
                original or undone.src,
                state,
                op_id,
                restored,
                renamed,
                code,
                message,
            )
        )


def _restore_operation(undone: Operation, root: Root | None) -> NewOperation:
    detail = {
        UNDO_OF: undone.id,
        ROOT_ID: None if root is None else root.id,
        SESSION: undone.detail.get(SESSION),
        MANIFEST: undone.detail.get(MANIFEST),
        STORED: undone.detail.get(STORED, {}),
    }
    if TARGET_ROOT_ID in undone.detail:
        detail[TARGET_ROOT_ID] = undone.detail[TARGET_ROOT_ID]
    return NewOperation(
        action=OpAction.RESTORE,
        backend=undone.backend,
        src=undone.dst or undone.src,
        dst=undone.src,
        file_id=undone.file_id,
        signature=undone.signature,
        full_hash=undone.full_hash,
        detail=detail,
    )


def _verify_copy(path: Path, copy: Operation, cancel: Callable[[], bool]) -> FileSignature:
    """The copy's signature, if it still holds what was copied."""
    try:
        digest, current = fsops.hash_with_signature(path, cancel)
    except FileChanged as exc:
        raise SafetyError(str(exc), code="stored_changed") from exc
    except SafetyError as exc:
        code = "stored_missing" if exc.code == "missing" else "stored_changed"
        raise SafetyError(str(exc), code=code) from exc
    except ActionError as exc:
        raise SafetyError(str(exc), code="stored_changed") from exc
    expected = copy.signature
    if expected is None or current.size != expected.size or digest != copy.full_hash:
        raise SafetyError(
            f"{display_path(path)} has changed since it was copied", code="stored_changed"
        )
    return current


def _verify_original(path: Path, copy: Operation, cancel: Callable[[], bool]) -> VerifiedFile:
    """The original stays instead of the copy, so its content is checked now."""
    try:
        digest, current = fsops.hash_with_signature(path, cancel)
    except FileChanged as exc:
        raise SafetyError(str(exc), code="original_changed") from exc
    except SafetyError as exc:
        code = _ORIGINAL_CODES.get(exc.code, "original_changed")
        raise SafetyError(f"the original: {exc}", code=code) from exc
    except ActionError as exc:
        raise SafetyError(f"the original: {exc}", code="original_changed") from exc
    if digest != copy.full_hash:
        raise SafetyError(
            f"the original, {display_path(path)}, is not the content that was copied",
            code="original_changed",
        )
    return VerifiedFile(path, current, digest)


# --- shared with recovery -----------------------------------------------------------


def index_after_restore(db: Database, undone: Operation, restored: Path, root: Root) -> None:
    """Bring the index row of a file that came back up to date.

    An organized file's row goes back with it, if it is still where organizing put it; a
    removed file's row becomes present again (``restore_index_row``).
    """
    if undone.action is OpAction.MOVE:
        _return_row(db, undone.file_id, undone.dst, restored)
        return
    copy_id = number_in(undone, COPY_OP)
    if copy_id is not None:
        _return_row(db, undone.file_id, OpLogRepo(db).get_operation(copy_id).dst, restored)
        return
    restore_index_row(db, undone, restored, root)


def _return_row(db: Database, file_id: int | None, organized: Path | None, restored: Path) -> None:
    if file_id is None or organized is None:
        return
    record = FilesRepo(db).get_many([file_id]).get(file_id)
    if record is None or record.status is not FileStatus.PRESENT or record.path != organized:
        return
    try:
        current = fsops.regular_signature(restored)
    except (SafetyError, ActionError):
        return
    place_index_row(db, file_id, restored, current)


def restore_index_row(db: Database, removal: Operation, restored: Path, root: Root) -> None:
    """Make the removed file's row present again, at the place it came back to.

    Left alone when the row is no longer the missing file at its original place: a rescan
    has given it to another file, and the next one will find the restored file as new.
    """
    if removal.file_id is None:
        return
    files = FilesRepo(db)
    record = files.get_many([removal.file_id]).get(removal.file_id)
    if (
        record is None
        or record.status is not FileStatus.MISSING
        or record.root_id != root.id
        or record.path != removal.src
    ):
        return
    try:
        current = fsops.regular_signature(restored)
        rel = Path(*fsops.parts_below(restored, root.path))
    except (SafetyError, ActionError):
        return
    unchanged = current.same_file(record.signature) and current.same_content_state(record.signature)
    if rel == record.rel_path and unchanged and current.nlink == record.signature.nlink:
        files.set_status([record.id], FileStatus.PRESENT)
        return
    scan = ScansRepo(db).latest()
    if scan is None:
        return
    files.move(FileMove(record.id, root.id, rel, current), scan.id)


def refresh_removal_session(repo: OpLogRepo, session_id: int) -> None:
    """Mark a session with something undone ``undone`` or ``partially_undone``."""
    undoable = [op for op in repo.operations(session_id) if op.action in UNDOABLE_ACTIONS]
    undone = any(op.state is OpState.UNDONE for op in undoable)
    left = any(op.state is OpState.DONE for op in undoable)
    if not undone:
        return
    state = SessionState.PARTIALLY_UNDONE if left else SessionState.UNDONE
    if repo.get_session(session_id).state is not state:
        repo.set_session_state(session_id, state)
