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

Move (organizing on one volume): the file is recognised by its identity, size and time. At
the destination only, it moved: ``done``, and the index row follows it. At the source only,
``failed``. At both or neither, ``needs_attention``.

Copy (organizing to another volume): the original must still hold the logged content, or
nothing is touched (``needs_attention``). The copy in place with that content, and no
temporary copy, is ``done``. Nothing in place is ``failed``; a temporary copy left beside it
is MediaSift's own and is removed. Anything else needs attention.

The removal of an original that was copied settles like any removal, but its index row
follows the copy; the removal of a copy by undo marks the copy ``undone``.

Import (a copy from outside the library): the source is never needed, as a card may be gone
by now. The copy in place with the logged content, and no temporary copy, is ``done``, and
the file is indexed. Nothing in place is ``failed``; a temporary copy left beside it is
MediaSift's own and is removed. Anything else needs attention. The removal of an imported
file by undo settles like any removal; when done, the import is ``undone`` and its index row
missing. An import that stopped this way can simply be run again: what was imported is known
content and is skipped.

Fixed tags (``retag``), and the restore that undoes them: two moves, decided together by the
content at the three places (``retag.swap_state``). Both done is ``done``. None done is
``failed``. Between the two, the file that was there is put back at once, and that is
``failed`` too, so the file's place is never left empty when it can be helped. A copy with new
tags that is no longer needed, or that was still being made (the session names it), is
MediaSift's own and is removed. Anything else needs attention.

Sessions left ``running`` become ``partial``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.actions import fsops
from mediasift.actions.backends import BACKENDS
from mediasift.actions.backends.base import RESTORED, Location, StoredFile, is_at
from mediasift.actions.importing import forget_imported, index_imported
from mediasift.actions.move import place_index_row
from mediasift.actions.oplog import (
    COPY_OP,
    IMPORTED_ID,
    RENAMED,
    STORED,
    TARGET_ROOT_ID,
    UNDO_OF,
    WHERE,
    OperationLog,
    number_in,
    planned_removal,
    root_id_of,
    temp_of,
)
from mediasift.actions.plan import BackendFactory
from mediasift.actions.retag import (
    RETAG,
    SwapState,
    drop_unfinished,
    index_new_content,
    read_metadata,
    swap_of,
    swap_state,
    take_back,
)
from mediasift.actions.undo import index_after_restore, refresh_removal_session
from mediasift.core.errors import LibraryError, MediaSiftError
from mediasift.core.types import FileSignature, FileStatus, Root
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, Operation, OpState, SessionKind, SessionState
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
        elif op.action is OpAction.MOVE:
            state, reason = _settle_move(db, oplog, op)
        elif op.action is OpAction.COPY:
            state, reason = _settle_copy(oplog, op)
        elif op.action is OpAction.IMPORT:
            state, reason = _settle_import(db, oplog, op, roots)
        elif op.action is OpAction.RETAG or op.backend == RETAG:
            state, reason = _settle_retag(db, oplog, op, roots)
        else:
            state, reason = _settle_restore(db, oplog, op, roots)
        log.warning("recovered operation %d (%s): %s, %s", op.id, op.action, state, reason)
        settled.append(Settled(op.id, op.action, state, reason))
    sessions = []
    undone = {_undone_session(oplog, s) for s in settled}
    for session in oplog.repo.sessions_in_state(SessionState.RUNNING):
        if session.kind is SessionKind.RETAG:
            drop_unfinished(oplog, session)
        oplog.repo.set_session_state(session.id, SessionState.PARTIAL, summary={"recovered": True})
        sessions.append(session.id)
        # An interrupted undo may have finished some files before the crash.
        undo_of = session.summary.get("undo_of")
        if session.kind is SessionKind.UNDO and isinstance(undo_of, int):
            undone.add(undo_of)
    for session_id in undone - {None}:
        assert session_id is not None
        refresh_removal_session(oplog.repo, session_id)
    return RecoveryReport(tuple(settled), tuple(sessions), tuple(oplog.problems))


def _undone_session(oplog: OperationLog, settled: Settled) -> int | None:
    """The session whose operation a settled restore (or removal of a copy) undid."""
    if settled.action not in (OpAction.RESTORE, OpAction.REMOVE):
        return None
    if settled.state is not OpState.DONE:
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
    oplog.settle(
        op,
        OpState.DONE,
        dst=stored.dst,
        detail={STORED: dict(stored.detail)},
        also=lambda: _index_after_removal(db, oplog, op),
    )
    return OpState.DONE, "the file was moved before the interruption"


def _index_after_removal(db: Database, oplog: OperationLog, op: Operation) -> None:
    """A removed file's row is missing; an organized original's row follows its copy."""
    undo_of, copy_id = number_in(op, UNDO_OF), number_in(op, COPY_OP)
    if undo_of is not None:
        undone = oplog.repo.finish_operation(undo_of, OpState.UNDONE)
        if undone.action is OpAction.IMPORT:
            forget_imported(db, undone)
    elif copy_id is not None:
        copy = oplog.repo.get_operation(copy_id)
        if copy.dst is not None:
            _place_at(db, op.file_id, copy.dst)
    elif op.file_id is not None:
        FilesRepo(db).set_status([op.file_id], FileStatus.MISSING)


def _place_at(db: Database, file_id: int | None, path: Path) -> None:
    try:
        current = fsops.regular_signature(path)
    except MediaSiftError:
        return
    place_index_row(db, file_id, path, current)


# --- organizing ---------------------------------------------------------------------


def _settle_move(db: Database, oplog: OperationLog, op: Operation) -> tuple[OpState, str]:
    expected, dst = op.signature, op.dst
    if expected is None or dst is None:
        return _attention(oplog, op, "the log does not say enough to find the file")
    try:
        at_source, at_destination = is_at(op.src, expected), is_at(dst, expected)
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the file could not be looked for: {exc}")
    if at_destination and not at_source:
        oplog.settle(op, OpState.DONE, also=lambda: _place_at(db, op.file_id, dst))
        return OpState.DONE, "the file was moved before the interruption"
    if at_source and not at_destination:
        reason = "interrupted before the move; nothing was moved"
        oplog.settle(op, OpState.FAILED, error=reason)
        return OpState.FAILED, reason
    where = "both places" if at_source else "neither place"
    return _attention(oplog, op, f"the file is at {where}")


def _settle_copy(oplog: OperationLog, op: Operation) -> tuple[OpState, str]:
    temp, dst = temp_of(op), op.dst
    if op.signature is None or op.full_hash is None or dst is None or temp is None:
        return _attention(oplog, op, "the log does not say enough to find the copy")
    if not _holds(op.src, op):
        return _attention(oplog, op, "the original is not the file that was being copied")
    try:
        in_place, half_made = fsops.stat_or_none(dst), fsops.stat_or_none(temp)
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the copy could not be looked for: {exc}")
    if in_place is not None and half_made is None:
        if not _holds(dst, op):
            return _attention(oplog, op, "the file at the destination is not the copy", dst)
        oplog.settle(op, OpState.DONE)
        return OpState.DONE, "the copy was in place before the interruption"
    if in_place is None:
        try:
            fsops.drop_own_temp(temp, max_size=op.signature.size)
        except MediaSiftError as exc:
            return _attention(oplog, op, f"the temporary copy was left: {exc}", temp)
        reason = "interrupted before the copy was in place; the original was not touched"
        oplog.settle(op, OpState.FAILED, error=reason)
        return OpState.FAILED, reason
    return _attention(oplog, op, "the copy is both in place and under its temporary name")


# --- import ---------------------------------------------------------------------------


def _settle_import(
    db: Database, oplog: OperationLog, op: Operation, roots: dict[int, Root]
) -> tuple[OpState, str]:
    """Like a copy, but the source is not looked at: the copy alone decides."""
    temp, dst = temp_of(op), op.dst
    target = roots.get(number_in(op, TARGET_ROOT_ID) or 0)
    if op.signature is None or op.full_hash is None or dst is None or temp is None:
        return _attention(oplog, op, "the log does not say enough to find the copy")
    try:
        in_place, half_made = fsops.stat_or_none(dst), fsops.stat_or_none(temp)
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the copy could not be looked for: {exc}")
    if in_place is not None and half_made is None:
        try:
            digest, current = fsops.hash_with_signature(dst)
        except MediaSiftError:
            return _attention(oplog, op, "the file at the destination cannot be read", dst)
        if digest != op.full_hash:
            return _attention(oplog, op, "the file at the destination is not the copy", dst)

        def index() -> dict[str, int] | None:
            if target is None:
                return None
            file_id = index_imported(db, target, dst, current, digest)
            return None if file_id is None else {IMPORTED_ID: file_id}

        oplog.settle(op, OpState.DONE, also=index)
        return OpState.DONE, "the copy was in place before the interruption"
    if in_place is None:
        try:
            fsops.drop_own_temp(temp, max_size=op.signature.size)
        except MediaSiftError as exc:
            return _attention(oplog, op, f"the temporary copy was left: {exc}", temp)
        reason = "interrupted before the copy was in place; the source was not touched"
        oplog.settle(op, OpState.FAILED, error=reason)
        return OpState.FAILED, reason
    return _attention(oplog, op, "the copy is both in place and under its temporary name")


# --- fixed tags -------------------------------------------------------------------------


def _settle_retag(
    db: Database, oplog: OperationLog, op: Operation, roots: dict[int, Root]
) -> tuple[OpState, str]:
    """A tag fix, or the restore that undoes one."""
    swap, root = swap_of(op), roots.get(root_id_of(op) or 0)
    if swap is None or root is None:
        return _attention(oplog, op, "the log does not say enough to find the files")
    try:
        found = swap_state(swap)
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the files could not be looked for: {exc}")
    if found is SwapState.UNCLEAR:
        where = next((p for p in (swap.away, swap.source) if _is_there(p)), None)
        return _attention(oplog, op, "the files are not where either step leaves them", where)
    if found is SwapState.DONE:
        return _swapped(db, oplog, op)
    reason = "interrupted before the file was replaced; nothing was moved"
    if found is SwapState.HALFWAY:
        try:
            take_back(swap, root)
        except MediaSiftError as exc:
            return _attention(oplog, op, f"the file could not be put back: {exc}", swap.away)
        reason = "interrupted while the file was replaced; it was put back"
    if op.action is OpAction.RETAG:
        try:
            fsops.drop_own_temp(swap.source, max_size=swap.incoming.size)
        except MediaSiftError as exc:
            return _attention(oplog, op, f"the temporary copy was left: {exc}", swap.source)
    oplog.settle(op, OpState.FAILED, error=reason)
    return OpState.FAILED, reason


def _is_there(path: Path) -> bool:
    try:
        return fsops.stat_or_none(path) is not None
    except MediaSiftError:
        return False


def _swapped(db: Database, oplog: OperationLog, op: Operation) -> tuple[OpState, str]:
    """Both moves were made: only the log and the index have to catch up."""
    swap = swap_of(op)
    assert swap is not None
    place, digest = swap.place, swap.incoming_hash
    try:
        current = fsops.regular_signature(place)
    except MediaSiftError as exc:
        return _attention(oplog, op, f"the file could not be looked at: {exc}")
    metadata = read_metadata(place)
    undo_of = number_in(op, UNDO_OF)

    def catch_up() -> None:
        if undo_of is not None:
            oplog.repo.finish_operation(undo_of, OpState.UNDONE)
        edition = op.id if undo_of is None else None
        index_new_content(db, op.file_id, place, current, digest, metadata, edition=edition)

    oplog.settle(op, OpState.DONE, also=catch_up)
    if undo_of is not None:
        oplog.note(oplog.repo.get_operation(undo_of), OpState.UNDONE)
    return OpState.DONE, "the file was replaced before the interruption"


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
        index_after_restore(db, removal, target, root)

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
