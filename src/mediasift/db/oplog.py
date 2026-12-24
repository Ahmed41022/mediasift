"""The operation log: sessions of actions on files, and each operation in them.

The log is append-only (triggers refuse deletes) and is written ahead of every move: an
operation is committed as ``pending`` before anything happens to the file, and settled
afterwards. Every write here is its own transaction, so it is on disk (``synchronous=FULL``)
before the caller goes on to touch a file.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from mediasift.core import paths
from mediasift.core.errors import LibraryError
from mediasift.core.types import FileSignature
from mediasift.db._util import dump_json, load_json, now, to_signed, to_unsigned
from mediasift.db.connection import Database


class SessionKind(StrEnum):
    """What a session does."""

    REMOVE = "remove"
    UNDO = "undo"
    ORGANIZE = "organize"
    IMPORT = "import"
    RETAG = "retag"


class SessionState(StrEnum):
    """Where a session stands. ``running`` after a restart means it was interrupted."""

    PLANNED = "planned"
    RUNNING = "running"
    DONE = "done"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    FAILED = "failed"
    UNDONE = "undone"
    PARTIALLY_UNDONE = "partially_undone"


class OpAction(StrEnum):
    """What an operation does to one file.

    ``move`` renames a file on its own volume and ``copy`` makes a verified copy on another
    one; both come from organizing. ``import`` makes a verified copy of a file from outside
    the library, whose source is never touched. ``retag`` puts a file with corrected tags in
    the place of the original, which goes to the quarantine. ``restore`` brings back what a
    ``remove``, a ``move`` or a ``retag`` took away.
    """

    REMOVE = "remove"
    RESTORE = "restore"
    MOVE = "move"
    COPY = "copy"
    IMPORT = "import"
    RETAG = "retag"


UNDOABLE_KINDS = frozenset(
    {SessionKind.REMOVE, SessionKind.ORGANIZE, SessionKind.IMPORT, SessionKind.RETAG}
)
"""Sessions that undo can take back. An undo is never undone itself."""

UNDOABLE_ACTIONS = frozenset(
    {OpAction.REMOVE, OpAction.MOVE, OpAction.COPY, OpAction.IMPORT, OpAction.RETAG}
)
"""Operations that undo takes back, newest first."""


class OpState(StrEnum):
    """Where one operation stands.

    ``pending`` is written before the file is touched; recovery settles what a crash left.
    ``needs_attention`` is never acted upon automatically. ``undone`` marks a removal whose
    file was restored.
    """

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    NEEDS_ATTENTION = "needs_attention"
    UNDONE = "undone"


@dataclass(frozen=True, slots=True)
class OpSession:
    """One run of the executor, of organizing, of an import, of fixing tags or of undo."""

    id: int
    kind: SessionKind
    state: SessionState
    created_at: str
    finished_at: str | None
    summary: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NewOperation:
    """An operation about to be logged.

    ``src`` is where the file is, ``dst`` where it is planned to go. ``signature`` and
    ``full_hash`` describe the file as it was verified right before the action.
    """

    action: OpAction
    backend: str
    src: Path
    dst: Path | None = None
    file_id: int | None = None
    signature: FileSignature | None = None
    full_hash: bytes | None = None
    keeper_path: Path | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Operation:
    """One logged operation."""

    id: int
    session_id: int
    seq: int
    action: OpAction
    backend: str
    state: OpState
    file_id: int | None
    src: Path
    dst: Path | None
    signature: FileSignature | None
    full_hash: bytes | None
    keeper_path: Path | None
    detail: Mapping[str, Any]
    error: str | None
    started_at: str
    finished_at: str | None


_SESSION_COLUMNS = "id, kind, state, created_at, finished_at, summary"
_OP_COLUMNS = (
    "id, session_id, seq, action, backend, state, file_id, src, dst, size, mtime_ns, dev, inode,"
    " full_hash, keeper_path, detail, error, started_at, finished_at"
)
_FINISHED = {
    SessionState.DONE,
    SessionState.PARTIAL,
    SessionState.CANCELLED,
    SessionState.FAILED,
    SessionState.UNDONE,
    SessionState.PARTIALLY_UNDONE,
}


class OpLogRepo:
    """Rows of op_sessions and operations."""

    def __init__(self, db: Database) -> None:
        self._db = db

    # --- sessions ---

    def create_session(
        self,
        kind: SessionKind,
        *,
        state: SessionState = SessionState.RUNNING,
        summary: Mapping[str, Any] | None = None,
    ) -> OpSession:
        """Start a session."""
        with self._db.transaction():
            cursor = self._db.execute(
                "INSERT INTO op_sessions (kind, state, created_at, summary) VALUES (?, ?, ?, ?)",
                (kind.value, state.value, now(), dump_json(summary or {})),
            )
            return self.get_session(cursor.lastrowid or 0)

    def get_session(self, session_id: int) -> OpSession:
        """A session by id."""
        row = self._db.execute(
            f"SELECT {_SESSION_COLUMNS} FROM op_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise LibraryError(f"there is no session with number {session_id}")
        return _session(row)

    def list_sessions(
        self, kind: SessionKind | None = None, *, limit: int = 100
    ) -> list[OpSession]:
        """Sessions, newest first."""
        where, params = ("", ()) if kind is None else (" WHERE kind = ?", (kind.value,))
        rows = self._db.execute(
            f"SELECT {_SESSION_COLUMNS} FROM op_sessions{where} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [_session(row) for row in rows]

    def sessions_in_state(self, state: SessionState) -> list[OpSession]:
        """Sessions in one state, oldest first."""
        rows = self._db.execute(
            f"SELECT {_SESSION_COLUMNS} FROM op_sessions WHERE state = ? ORDER BY id",
            (state.value,),
        ).fetchall()
        return [_session(row) for row in rows]

    def set_session_state(
        self,
        session_id: int,
        state: SessionState,
        *,
        summary: Mapping[str, Any] | None = None,
    ) -> OpSession:
        """Change a session's state; finished states record when. ``summary`` is merged."""
        with self._db.transaction():
            current = self.get_session(session_id)
            merged = {**current.summary, **(summary or {})}
            finished = now() if state in _FINISHED else None
            self._db.execute(
                "UPDATE op_sessions SET state = ?, finished_at = ?, summary = ? WHERE id = ?",
                (state.value, finished, dump_json(merged), session_id),
            )
            return self.get_session(session_id)

    def latest_with_state(
        self, kind: SessionKind, op_state: OpState, action: OpAction
    ) -> OpSession | None:
        """The newest session of a kind that has an operation in this state."""
        row = self._db.execute(
            f"SELECT {_SESSION_COLUMNS} FROM op_sessions s WHERE s.kind = ? AND EXISTS ("
            " SELECT 1 FROM operations o WHERE o.session_id = s.id AND o.state = ?"
            " AND o.action = ?) ORDER BY s.id DESC LIMIT 1",
            (kind.value, op_state.value, action.value),
        ).fetchone()
        return None if row is None else _session(row)

    def latest_undoable(self) -> OpSession | None:
        """The newest session of an undoable kind with something left to undo."""
        kinds = sorted(kind.value for kind in UNDOABLE_KINDS)
        actions = sorted(action.value for action in UNDOABLE_ACTIONS)
        row = self._db.execute(
            f"SELECT {_SESSION_COLUMNS} FROM op_sessions s WHERE s.kind IN ({_marks(kinds)})"
            " AND EXISTS (SELECT 1 FROM operations o WHERE o.session_id = s.id AND o.state = ?"
            f" AND o.action IN ({_marks(actions)})) ORDER BY s.id DESC LIMIT 1",
            (*kinds, OpState.DONE.value, *actions),
        ).fetchone()
        return None if row is None else _session(row)

    # --- operations ---

    def add_operation(
        self,
        session_id: int,
        new: NewOperation,
        *,
        state: OpState = OpState.PENDING,
        error: str | None = None,
    ) -> Operation:
        """Log an operation, ``pending`` unless it is settled already (a skipped item)."""
        sig = new.signature
        finished = None if state is OpState.PENDING else now()
        with self._db.transaction():
            seq = self._db.execute(
                "SELECT coalesce(max(seq), 0) + 1 FROM operations WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            cursor = self._db.execute(
                f"INSERT INTO operations ({_OP_COLUMNS.removeprefix('id, ')})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    seq,
                    new.action.value,
                    new.backend,
                    state.value,
                    new.file_id,
                    paths.path_to_bytes(new.src),
                    _optional_path(new.dst),
                    None if sig is None else sig.size,
                    None if sig is None else sig.mtime_ns,
                    None if sig is None else to_signed(sig.dev),
                    None if sig is None else to_signed(sig.inode),
                    new.full_hash,
                    _optional_path(new.keeper_path),
                    dump_json(new.detail),
                    error,
                    now(),
                    finished,
                ),
            )
            return self.get_operation(cursor.lastrowid or 0)

    def finish_operation(
        self,
        operation_id: int,
        state: OpState,
        *,
        dst: Path | None = None,
        detail: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> Operation:
        """Settle an operation. ``dst`` replaces the planned place; ``detail`` is merged."""
        with self._db.transaction():
            current = self.get_operation(operation_id)
            merged = {**current.detail, **(detail or {})}
            place = current.dst if dst is None else dst
            self._db.execute(
                "UPDATE operations SET state = ?, dst = ?, detail = ?, error = ?, finished_at = ?"
                " WHERE id = ?",
                (
                    state.value,
                    _optional_path(place),
                    dump_json(merged),
                    error,
                    now(),
                    operation_id,
                ),
            )
            return self.get_operation(operation_id)

    def get_operation(self, operation_id: int) -> Operation:
        """An operation by id."""
        rows = self._select("id = ?", (operation_id,))
        if not rows:
            raise LibraryError(f"there is no operation with number {operation_id}")
        return rows[0]

    def operations(self, session_id: int) -> list[Operation]:
        """The operations of a session in the order they were carried out."""
        return self._select("session_id = ?", (session_id,))

    def undoing(self, operation_id: int) -> list[Operation]:
        """The operations that undo ``operation_id`` (``detail.undo_of``), oldest first."""
        return self._select(
            "json_extract(detail, '$.undo_of') = ? AND action IN ('restore', 'remove')",
            (operation_id,),
        )

    def edition_of(self, file_id: int) -> int:
        """The operation that wrote the tags the file has now, 0 when they are its own. Ask it
        once the operation that was undone is marked so."""
        row = self._db.execute(
            "SELECT coalesce(max(id), 0) FROM operations"
            " WHERE file_id = ? AND action = ? AND state = ?",
            (file_id, OpAction.RETAG.value, OpState.DONE.value),
        ).fetchone()
        return int(row[0])

    def pending(self) -> list[Operation]:
        """Operations a crash interrupted, oldest first."""
        return self._select("state = ?", (OpState.PENDING.value,))

    def _select(self, where: str, params: tuple[Any, ...]) -> list[Operation]:
        rows = self._db.execute(
            f"SELECT {_OP_COLUMNS} FROM operations WHERE {where} ORDER BY session_id, seq",
            params,
        ).fetchall()
        return [_operation(row) for row in rows]


def _marks(values: list[str]) -> str:
    return ",".join("?" * len(values))


def _optional_path(path: Path | None) -> bytes | None:
    return None if path is None else paths.path_to_bytes(path)


def _session(row: tuple[Any, ...]) -> OpSession:
    session_id, kind, state, created, finished, summary = row
    return OpSession(
        session_id, SessionKind(kind), SessionState(state), created, finished, load_json(summary)
    )


def _operation(row: tuple[Any, ...]) -> Operation:
    (
        op_id,
        session_id,
        seq,
        action,
        backend,
        state,
        file_id,
        src,
        dst,
        size,
        mtime_ns,
        dev,
        inode,
        full_hash,
        keeper,
        detail,
        error,
        started,
        finished,
    ) = row
    signature = None
    if size is not None and mtime_ns is not None:
        signature = FileSignature(size, mtime_ns, to_unsigned(dev or 0), to_unsigned(inode or 0))
    return Operation(
        id=op_id,
        session_id=session_id,
        seq=seq,
        action=OpAction(action),
        backend=backend,
        state=OpState(state),
        file_id=file_id,
        src=paths.bytes_to_path(src),
        dst=None if dst is None else paths.bytes_to_path(dst),
        signature=signature,
        full_hash=full_hash,
        keeper_path=None if keeper is None else paths.bytes_to_path(keeper),
        detail=load_json(detail),
        error=error,
        started_at=started,
        finished_at=finished,
    )
