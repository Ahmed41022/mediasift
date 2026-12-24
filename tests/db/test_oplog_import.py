"""Migration 0005: the log accepts import sessions and imports; old libraries upgrade."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mediasift.db.connection import BACKUP_FOLDER, Database
from mediasift.db.migrate import load_migrations
from mediasift.db.oplog import NewOperation, OpAction, OpLogRepo, OpState, SessionKind


def test_an_organize_library_is_upgraded_and_keeps_its_log(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    shipped = load_migrations()
    assert shipped[4].name == "import"
    with Database.open(folder, migrations=shipped[:4]) as old:
        repo = OpLogRepo(old)
        organize = repo.create_session(SessionKind.ORGANIZE)
        moved = repo.add_operation(organize.id, NewOperation(OpAction.MOVE, "move", Path("a")))
        repo.finish_operation(moved.id, OpState.DONE)
        with pytest.raises(sqlite3.IntegrityError, match="unknown session"):
            repo.create_session(SessionKind.IMPORT)  # the old triggers refuse it
        with pytest.raises(sqlite3.IntegrityError, match="unknown operation"):
            repo.add_operation(organize.id, NewOperation(OpAction.IMPORT, "import", Path("b")))
    with Database.open(folder) as db:
        repo = OpLogRepo(db)
        [kept] = repo.list_sessions()
        assert (kept.id, kept.kind) == (organize.id, SessionKind.ORGANIZE)
        assert [op.state for op in repo.operations(kept.id)] == [OpState.DONE]
        session = repo.create_session(SessionKind.IMPORT)
        added = repo.add_operation(session.id, NewOperation(OpAction.IMPORT, "import", Path("c")))
        repo.finish_operation(added.id, OpState.DONE)
        assert repo.latest_undoable() == repo.get_session(session.id)
        versions = db.execute("SELECT version FROM schema_migrations").fetchall()
        assert [v for (v,) in versions] == [m.version for m in shipped]
    assert len(list((folder / BACKUP_FOLDER).iterdir())) == 1


def test_unknown_kinds_and_actions_are_still_refused(tmp_path: Path) -> None:
    with Database.open(tmp_path / "library") as db:
        with pytest.raises(sqlite3.IntegrityError, match="unknown session"):
            db.execute(
                "INSERT INTO op_sessions (kind, state, created_at) VALUES ('export', 'done', 'z')"
            )
        session = OpLogRepo(db).create_session(SessionKind.IMPORT)
        with pytest.raises(sqlite3.IntegrityError, match="unknown operation"):
            db.execute(
                "INSERT INTO operations (session_id, seq, action, backend, state, src,"
                " started_at) VALUES (?, 1, 'delete', 'x', 'done', x'61', 'now')",
                (session.id,),
            )
