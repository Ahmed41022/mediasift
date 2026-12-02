"""Migration 0004: the log accepts organize sessions, moves and copies; old libraries upgrade."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mediasift.db.connection import BACKUP_FOLDER, Database
from mediasift.db.migrate import load_migrations
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    OpLogRepo,
    OpState,
    SessionKind,
    SessionState,
)


def test_an_existing_library_is_upgraded_and_keeps_its_log(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    shipped = load_migrations()
    assert shipped[3].name == "organize"
    with Database.open(folder, migrations=shipped[:3]) as old:
        repo = OpLogRepo(old)
        session = repo.create_session(SessionKind.REMOVE)
        repo.add_operation(session.id, NewOperation(OpAction.REMOVE, "quarantine", Path("a")))
        with pytest.raises(sqlite3.IntegrityError, match="unknown session"):
            repo.create_session(SessionKind.ORGANIZE)  # the old triggers refuse it
    with Database.open(folder) as db:
        repo = OpLogRepo(db)
        [kept] = repo.list_sessions()
        assert (kept.id, kept.kind) == (session.id, SessionKind.REMOVE)
        [op] = repo.operations(kept.id)
        assert (op.action, op.state) == (OpAction.REMOVE, OpState.PENDING)
        organize = repo.create_session(SessionKind.ORGANIZE)
        for action in (OpAction.MOVE, OpAction.COPY):
            added = repo.add_operation(organize.id, NewOperation(action, "x", Path("b")))
            repo.finish_operation(added.id, OpState.DONE)
        assert repo.latest_undoable() == repo.get_session(organize.id)
        versions = db.execute("SELECT version FROM schema_migrations").fetchall()
        assert [v for (v,) in versions] == [m.version for m in shipped]
    assert len(list((folder / BACKUP_FOLDER).iterdir())) == 1


def test_unknown_kinds_and_actions_are_still_refused(tmp_path: Path) -> None:
    with Database.open(tmp_path / "library") as db:
        with pytest.raises(sqlite3.IntegrityError, match="unknown session"):
            db.execute(
                "INSERT INTO op_sessions (kind, state, created_at) VALUES ('rename', 'done', 'z')"
            )
        session = OpLogRepo(db).create_session(SessionKind.ORGANIZE)
        with pytest.raises(sqlite3.IntegrityError, match="unknown operation"):
            db.execute(
                "INSERT INTO operations (session_id, seq, action, backend, state, src,"
                " started_at) VALUES (?, 1, 'delete', 'x', 'done', x'61', 'now')",
                (session.id,),
            )
        OpLogRepo(db).set_session_state(session.id, SessionState.UNDONE)


def test_latest_undoable_skips_undo_sessions_and_what_is_undone(tmp_path: Path) -> None:
    with Database.open(tmp_path / "library") as db:
        repo = OpLogRepo(db)
        removal = repo.create_session(SessionKind.REMOVE)
        op = repo.add_operation(removal.id, NewOperation(OpAction.REMOVE, "quarantine", Path("a")))
        repo.finish_operation(op.id, OpState.DONE)
        undo = repo.create_session(SessionKind.UNDO)
        copy_removal = repo.add_operation(
            undo.id,
            NewOperation(OpAction.REMOVE, "quarantine", Path("c"), detail={"undo_of": op.id}),
        )
        repo.finish_operation(copy_removal.id, OpState.DONE)
        assert repo.latest_undoable() == repo.get_session(removal.id)
        assert [o.id for o in repo.undoing(op.id)] == [copy_removal.id]
        repo.finish_operation(op.id, OpState.UNDONE)
        assert repo.latest_undoable() is None
