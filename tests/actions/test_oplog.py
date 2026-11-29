"""The operation log repository and the write-ahead order of ``OperationLog``."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.actions.manifest import read_manifest
from mediasift.actions.oplog import MANIFEST, OperationLog, new_folder_name
from mediasift.core.errors import ActionError
from mediasift.core.types import FileSignature
from mediasift.db.connection import Database
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    OpLogRepo,
    OpState,
    SessionKind,
    SessionState,
)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database.open(tmp_path / "library") as database:
        yield database


def removal(tmp_path: Path, **changes: object) -> NewOperation:
    values: dict[str, object] = {
        "action": OpAction.REMOVE,
        "backend": "quarantine",
        "src": tmp_path / "صورة.jpg",
        "dst": tmp_path / "q" / "صورة.jpg",
        "file_id": 3,
        "signature": FileSignature(5, 10**18, 2**64 - 2, 2**63 + 1),
        "full_hash": bytes(32),
        "keeper_path": tmp_path / "keep.jpg",
        "detail": {"root_id": 1, "session": "s1"},
    }
    values.update(changes)
    return NewOperation(**values)  # type: ignore[arg-type]


def test_operations_round_trip(db: Database, tmp_path: Path) -> None:
    repo = OpLogRepo(db)
    session = repo.create_session(SessionKind.REMOVE, summary={"backend": "quarantine"})
    assert session.state is SessionState.RUNNING and session.finished_at is None
    new = removal(tmp_path)
    op = repo.add_operation(session.id, new)
    assert (op.state, op.seq, op.finished_at) == (OpState.PENDING, 1, None)
    assert (op.src, op.dst, op.signature, op.full_hash) == (
        new.src,
        new.dst,
        FileSignature(5, 10**18, 2**64 - 2, 2**63 + 1),
        bytes(32),
    )
    second = repo.add_operation(session.id, removal(tmp_path, src=tmp_path / "b.jpg"))
    assert second.seq == 2
    done = repo.finish_operation(op.id, OpState.DONE, dst=tmp_path / "x.jpg", detail={"a": 1})
    assert done.state is OpState.DONE and done.dst == tmp_path / "x.jpg"
    assert done.detail == {"root_id": 1, "session": "s1", "a": 1}
    assert done.finished_at is not None
    assert repo.pending() == [second]
    assert [o.id for o in repo.operations(session.id)] == [op.id, second.id]


def test_sessions_record_state_and_merge_summaries(db: Database) -> None:
    repo = OpLogRepo(db)
    session = repo.create_session(SessionKind.REMOVE, summary={"a": 1})
    finished = repo.set_session_state(session.id, SessionState.DONE, summary={"b": 2})
    assert finished.state is SessionState.DONE and finished.finished_at is not None
    assert finished.summary == {"a": 1, "b": 2}
    assert repo.sessions_in_state(SessionState.DONE) == [finished]
    assert repo.list_sessions(SessionKind.UNDO) == []


def test_latest_session_with_done_removals(db: Database, tmp_path: Path) -> None:
    repo = OpLogRepo(db)
    first = repo.create_session(SessionKind.REMOVE)
    op = repo.add_operation(first.id, removal(tmp_path))
    repo.finish_operation(op.id, OpState.DONE)
    second = repo.create_session(SessionKind.REMOVE)
    repo.add_operation(second.id, removal(tmp_path), state=OpState.SKIPPED, error="no")
    found = repo.latest_with_state(SessionKind.REMOVE, OpState.DONE, OpAction.REMOVE)
    assert found is not None and found.id == first.id


def test_the_log_is_append_only(db: Database, tmp_path: Path) -> None:
    repo = OpLogRepo(db)
    session = repo.create_session(SessionKind.REMOVE)
    repo.add_operation(session.id, removal(tmp_path))
    for table in ("operations", "op_sessions"):
        with pytest.raises(sqlite3.IntegrityError), db.transaction():
            db.execute(f"DELETE FROM {table}")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE operations SET state = 'gone'",
        "UPDATE operations SET action = 'delete'",
        "UPDATE op_sessions SET state = 'finished'",
        "UPDATE op_sessions SET kind = 'purge'",
    ],
)
def test_unknown_states_are_refused(db: Database, tmp_path: Path, sql: str) -> None:
    repo = OpLogRepo(db)
    session = repo.create_session(SessionKind.REMOVE)
    repo.add_operation(session.id, removal(tmp_path))
    with pytest.raises(sqlite3.IntegrityError), db.transaction():
        db.execute(sql)


def test_pending_is_committed_before_the_manifest_and_both_before_returning(
    db: Database, tmp_path: Path
) -> None:
    log = OperationLog(db)
    session = log.repo.create_session(SessionKind.REMOVE)
    manifest = tmp_path / "manifest.jsonl"
    op = log.log_pending(session.id, removal(tmp_path, detail={MANIFEST: str(manifest)}))
    # Another connection sees the row: it is committed, not just written.
    with Database.open(tmp_path / "library", write=False) as reader:
        assert [o.id for o in OpLogRepo(reader).pending()] == [op.id]
    assert [(e.operation_id, e.event) for e in read_manifest(manifest)] == [(op.id, "pending")]
    log.settle(op, OpState.DONE)
    assert [e.event for e in read_manifest(manifest)] == ["pending", "done"]


def test_unwritable_manifest_fails_the_operation_before_anything_moves(
    db: Database, tmp_path: Path
) -> None:
    log = OperationLog(db)
    session = log.repo.create_session(SessionKind.REMOVE)
    nowhere = tmp_path / "missing folder" / "manifest.jsonl"
    with pytest.raises(ActionError):
        log.log_pending(session.id, removal(tmp_path, detail={MANIFEST: str(nowhere)}))
    [op] = log.repo.operations(session.id)
    assert op.state is OpState.FAILED and op.error


def test_folder_names_are_valid_and_unique() -> None:
    names = {new_folder_name(1) for _ in range(20)}
    assert len(names) == 20
    assert all(name[0].isdigit() and "-1-" in name for name in names)
