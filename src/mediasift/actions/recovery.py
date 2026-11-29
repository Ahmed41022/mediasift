"""Settle what a crash left behind. Call ``recover`` when the library is opened for writing.

Every ``pending`` operation is decided by looking at the disk, never by guessing:

Removal (the backend's ``locate`` says where the file is):

* at the destination only: it moved. The stored file is hashed; the expected content makes it
  ``done`` (and the index row ``missing``), anything else ``needs_attention``;
* at the source only: nothing happened. The file there is hashed first, because a file system
  may give a new file the number of a deleted one: the expected content makes it ``failed``
  ("interrupted before the move"), anything else ``needs_attention``;
* at both places, or at neither: ``needs_attention``. Nothing is touched automatically.

Restore (from an interrupted undo): the stored file still where it was and nothing restored
means ``failed`` (undo can simply run again); the file found at its original place, or beside
it under a "restored" name, and nowhere else, means ``done``; anything else
``needs_attention``.

Sessions left ``running`` become ``partial``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.actions import fsops
from mediasift.actions.backends import BACKENDS
from mediasift.actions.backends.base import RESTORED, Location, StoredFile, is_at
from mediasift.actions.oplog import (
    RENAMED,
    STORED,
    UNDO_OF,
    WHERE,
    OperationLog,
    planned_removal,
    root_id_of,
)
from mediasift.actions.plan import BackendFactory
from mediasift.actions.undo import refresh_removal_session, restore_index_row
from mediasift.core.errors import LibraryError, MediaSiftError
from mediasift.core.types import FileSignature, FileStatus, Root
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, Operation, OpState, SessionState
from mediasift.db.roots import RootsRepo

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Settled:
    """How one pending operation was settled."""

    operation_id: int
    action: OpAction
    state: OpState
    reason: str


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """What recovery did. Empty when the last run ended cleanly."""

    settled: tuple[Settled, ...] = ()
    sessions: tuple[int, ...] = ()
    problems: tuple[str, ...] = field(default_factory=tuple)

    @property
    def needs_attention(self) -> list[Settled]:
        return [s for s in self.settled if s.state is OpState.NEEDS_ATTENTION]


def recover(db: Database, *, backends: BackendFactory = BACKENDS.get) -> RecoveryReport:
    """Settle every pending operation and every interrupted session."""
    if not db.writable:
        raise LibraryError("the library is open for reading only; it cannot be recovered")
    oplog = OperationLog(db)
    roots = {root.id: root for root in RootsRepo(db).list()}
    settled = []
    for op in oplog.repo.pending():
        if op.action is OpAction.REMOVE:
            state, reason = _settle_removal(db, oplog, op, roots, backends)
        else:
            state, reason = _settle_restore(db, oplog, op, roots)
        log.warning("recovered operation %d (%s): %s, %s", op.id, op.action, state, reason)
        settled.append(Settled(op.id, op.action, state, reason))
    sessions = []
    for session in oplog.repo.sessions_in_state(SessionState.RUNNING):
        oplog.repo.set_session_state(session.id, SessionState.PARTIAL, summary={"recovered": True})
        sessions.append(session.id)
    for session_id in {_undone_session(oplog, s) for s in settled} - {None}:
        assert session_id is not None
        refresh_removal_session(oplog.repo, session_id)
    return RecoveryReport(tuple(settled), tuple(sessions), tuple(oplog.problems))


def _undone_session(oplog: OperationLog, settled: Settled) -> int | None:
    if settled.action is not OpAction.RESTORE or settled.state is not OpState.DONE:
        return None
    undo_of = oplog.repo.get_operation(settled.operation_id).detail.get(UNDO_OF)
    if not isinstance(undo_of, int):
        return None
    return oplog.repo.get_operation(undo_of).session_id


# --- removals -----------------------------------------------------------------------


def _settle_removal(
    db: Database,
    oplog: OperationLog,
    op: Operation,
    roots: dict[int, Root],
    backends: BackendFactory,
) -> tuple[OpState, str]:
    expected = op.signature
    root = roots.get(root_id_of(op) or 0)
    if expected is None or root is None:
        return _attention(oplog, op, "the log does not say enough to find the file")
    try:
        backend = backends(op.backend)
        located = backend.locate(planned_removal(op, root), expected)
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the file could not be looked for: {exc}")
    if located.location is Location.DESTINATION and located.stored is not None:
        return _moved(db, oplog, op, located.stored)
    if located.location is Location.SOURCE:
        if not _holds(op.src, op):
            return _attention(oplog, op, "the file at the original place is not the one logged")
        reason = "interrupted before the move; nothing was moved"
        oplog.settle(op, OpState.FAILED, error=reason)
        return OpState.FAILED, reason
    return _attention(oplog, op, f"the file is at {located.location.value} places")


def _moved(
    db: Database, oplog: OperationLog, op: Operation, stored: StoredFile
) -> tuple[OpState, str]:
    if not _holds(stored.dst, op):
        return _attention(oplog, op, "the stored file is not the one logged", stored.dst)
    files = FilesRepo(db)

    def mark_missing() -> None:
        if op.file_id is not None:
            files.set_status([op.file_id], FileStatus.MISSING)

    oplog.settle(
        op, OpState.DONE, dst=stored.dst, detail={STORED: dict(stored.detail)}, also=mark_missing
    )
    return OpState.DONE, "the file was moved before the interruption"


# --- restores -----------------------------------------------------------------------


def _settle_restore(
    db: Database, oplog: OperationLog, op: Operation, roots: dict[int, Root]
) -> tuple[OpState, str]:
    expected, original = op.signature, op.dst
    undo_of = op.detail.get(UNDO_OF)
    root = roots.get(root_id_of(op) or 0)
    if expected is None or original is None or not isinstance(undo_of, int) or root is None:
        return _attention(oplog, op, "the log does not say enough to find the file")
    try:
        still_stored = is_at(op.src, expected)
        places = [path for path in _restore_places(original) if is_at(path, expected)]
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the file could not be looked for: {exc}")
    if still_stored and not places:
        reason = "interrupted before the file was restored; nothing was moved"
        oplog.settle(op, OpState.FAILED, error=reason)
        return OpState.FAILED, reason
    if still_stored or len(places) != 1:
        return _attention(oplog, op, "the file is at several places, or at none")
    target = places[0]
    if not _holds(target, op):
        return _attention(oplog, op, "the restored file is not the one logged", target)
    removal = oplog.repo.get_operation(undo_of)

    def restore_row() -> None:
        oplog.repo.finish_operation(removal.id, OpState.UNDONE)
        restore_index_row(db, removal, target, root)

    oplog.settle(
        op, OpState.DONE, dst=target, detail={RENAMED: target != original}, also=restore_row
    )
    oplog.note(oplog.repo.get_operation(removal.id), OpState.UNDONE)
    return OpState.DONE, "the file was restored before the interruption"


def _restore_places(original: Path) -> list[Path]:
    """The original place and the "restored" names a restore may have used, while they exist."""
    places = [original]
    for name in fsops.numbered(original.name, RESTORED):
        candidate = original.with_name(name)
        if fsops.stat_or_none(candidate) is None:
            break
        places.append(candidate)
    return places


# --- shared -------------------------------------------------------------------------


def _holds(path: Path, op: Operation) -> bool:
    """True when the file at ``path`` has the logged content (or, without a hash, identity)."""
    expected: FileSignature | None = op.signature
    if expected is None:
        return False
    try:
        if op.full_hash is None:
            return is_at(path, expected)
        return fsops.hash_file(path) == op.full_hash
    except MediaSiftError:
        return False


def _attention(
    oplog: OperationLog, op: Operation, reason: str, where: Path | None = None
) -> tuple[OpState, str]:
    detail = {} if where is None else {WHERE: str(where)}
    oplog.settle(op, OpState.NEEDS_ATTENTION, detail=detail, error=reason)
    return OpState.NEEDS_ATTENTION, reason
