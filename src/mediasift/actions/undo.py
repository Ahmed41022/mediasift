"""Undo a removal session: bring its files back, newest first, never overwriting.

Undo is a session of its own, with one ``restore`` operation per file, linked to the removal
by ``detail.undo_of`` and logged ahead like every other move. A restored removal becomes
``undone``; what could not be restored stays ``done``, so running undo on the same session
again continues with what is left.

* The original place is taken: the file comes back beside it as ``name (restored N).ext``.
* Its folder is gone: it is created again.
* The stored file is gone or changed: reported (``needs_attention``), not restored, the rest
  continues.
* Undoing an undo is refused: run the removal again instead.

The index row of a restored file becomes ``present`` again, at its new place if it was
renamed, unless the index has moved on (a rescan gave that row to another file meanwhile); then
the next scan finds the restored file.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.actions import fsops
from mediasift.actions.backends import BACKENDS, RemovalBackend
from mediasift.actions.backends.base import RestoredFile, RestoreRequest
from mediasift.actions.oplog import (
    CODE,
    MANIFEST,
    RENAMED,
    ROOT_ID,
    SESSION,
    STORED,
    UNDO_OF,
    WHERE,
    OperationLog,
    root_id_of,
    stored_file,
)
from mediasift.actions.plan import BackendFactory
from mediasift.core.errors import (
    ActionError,
    JobCancelled,
    LibraryError,
    MediaSiftError,
    SafetyError,
)
from mediasift.core.paths import display_path
from mediasift.core.types import FileStatus, Root
from mediasift.db.connection import Database
from mediasift.db.files import FileMove, FilesRepo
from mediasift.db.oplog import (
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

# The stored file is not what was removed: a person has to look.
_ATTENTION_CODES = {"stored_missing", "stored_changed"}


@dataclass(frozen=True, slots=True)
class UndoResult:
    """What happened to one removed file."""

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
    """Restore the files of a removal session; the latest one with anything left by default.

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
    todo = [
        op
        for op in reversed(oplog.repo.operations(session.id))
        if op.action is OpAction.REMOVE and op.state is OpState.DONE
    ]
    if not todo:
        raise SafetyError(f"session {session.id} has nothing left to undo", code="nothing_to_undo")
    return _Undo(db, oplog, session, job, backends).run(todo)


def _session_to_undo(repo: OpLogRepo, session_id: int | None) -> OpSession:
    if session_id is None:
        found = repo.latest_with_state(SessionKind.REMOVE, OpState.DONE, OpAction.REMOVE)
        if found is None:
            raise SafetyError("there is nothing to undo", code="nothing_to_undo")
        return found
    session = repo.get_session(session_id)
    if session.kind is not SessionKind.REMOVE:
        raise SafetyError(
            f"session {session_id} is an undo, which cannot be undone; apply the decisions "
            "again instead",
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
    ) -> None:
        self._db = db
        self._log = oplog
        self._target = session
        self._job = job
        self._backends = backends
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

    def _one(self, removal: Operation) -> None:
        root = self._roots.get(root_id_of(removal) or 0)
        new = _restore_operation(removal, root)
        if root is None or removal.signature is None or new.dst is None:
            message = f"the folder of {display_path(removal.src)} is no longer in the library"
            self._log.log_settled(self._session_id, new, OpState.SKIPPED, message)
            self._add(removal, None, OpState.SKIPPED, code="outside_root", message=message)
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
        self._restore(backend, removal, op, request, root)

    def _is_cancelled(self) -> bool:
        return self._job.cancelled

    def _restore(
        self,
        backend: RemovalBackend,
        removal: Operation,
        op: Operation,
        request: RestoreRequest,
        root: Root,
    ) -> None:
        try:
            restored = backend.restore(request)
        except fsops.MisplacedFile as exc:
            self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(removal, op.id, OpState.NEEDS_ATTENTION, message=str(exc))
        except SafetyError as exc:
            state = OpState.NEEDS_ATTENTION if exc.code in _ATTENTION_CODES else OpState.SKIPPED
            self._log.settle(op, state, detail={CODE: exc.code}, error=str(exc))
            self._add(removal, op.id, state, code=exc.code, message=str(exc))
        except JobCancelled:
            self._log.settle(op, OpState.FAILED, error="cancelled before the file was restored")
            raise
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(removal, op.id, OpState.FAILED, message=str(exc))
        else:
            self._restored(removal, op, restored, root)

    def _restored(
        self, removal: Operation, op: Operation, restored: RestoredFile, root: Root
    ) -> None:
        def mark() -> None:
            self._log.repo.finish_operation(removal.id, OpState.UNDONE)
            restore_index_row(self._db, removal, restored.path, root)

        self._log.settle(
            op, OpState.DONE, dst=restored.path, detail={RENAMED: restored.renamed}, also=mark
        )
        self._log.note(self._log.repo.get_operation(removal.id), OpState.UNDONE)
        if restored.renamed:
            log.info("%s came back as %s", display_path(removal.src), display_path(restored.path))
        self._add(removal, op.id, OpState.DONE, restored=restored.path, renamed=restored.renamed)

    def _add(
        self,
        removal: Operation,
        op_id: int | None,
        state: OpState,
        *,
        restored: Path | None = None,
        renamed: bool = False,
        code: str | None = None,
        message: str = "",
    ) -> None:
        self._results.append(
            UndoResult(
                removal.id,
                removal.file_id,
                removal.src,
                state,
                op_id,
                restored,
                renamed,
                code,
                message,
            )
        )


def _restore_operation(removal: Operation, root: Root | None) -> NewOperation:
    detail = {
        UNDO_OF: removal.id,
        ROOT_ID: None if root is None else root.id,
        SESSION: removal.detail.get(SESSION),
        MANIFEST: removal.detail.get(MANIFEST),
        STORED: removal.detail.get(STORED, {}),
    }
    return NewOperation(
        action=OpAction.RESTORE,
        backend=removal.backend,
        src=removal.dst or removal.src,
        dst=removal.src,
        file_id=removal.file_id,
        signature=removal.signature,
        full_hash=removal.full_hash,
        detail=detail,
    )


# --- shared with recovery -----------------------------------------------------------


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
    """Mark a removal session ``undone`` or ``partially_undone`` from its operations."""
    removals = [op for op in repo.operations(session_id) if op.action is OpAction.REMOVE]
    undone = any(op.state is OpState.UNDONE for op in removals)
    left = any(op.state is OpState.DONE for op in removals)
    if not undone:
        return
    state = SessionState.PARTIALLY_UNDONE if left else SessionState.UNDONE
    if repo.get_session(session_id).state is not state:
        repo.set_session_state(session_id, state)
