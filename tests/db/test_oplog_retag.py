"""Migration 0006: the log accepts tag sessions and tag fixes; old libraries upgrade."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mediasift.db.connection import BACKUP_FOLDER, Database
from mediasift.db.migrate import load_migrations
from mediasift.db.oplog import NewOperation, OpAction, OpLogRepo, OpState, SessionKind


def test_an_older_library_is_upgraded_and_keeps_its_log(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    shipped = load_migrations()
    assert shipped[5].name == "retag"
    with Database.open(folder, migrations=shipped[:5]) as old:
        repo = OpLogRepo(old)
        imported = repo.create_session(SessionKind.IMPORT)
        done = repo.add_operation(imported.id, NewOperation(OpAction.IMPORT, "import", Path("a")))
        repo.finish_operation(done.id, OpState.DONE)
        with pytest.raises(sqlite3.IntegrityError, match="unknown session"):
            repo.create_session(SessionKind.RETAG)  # the old triggers refuse it
        with pytest.raises(sqlite3.IntegrityError, match="unknown operation"):
            repo.add_operation(imported.id, NewOperation(OpAction.RETAG, "retag", Path("b")))
    with Database.open(folder) as db:
        repo = OpLogRepo(db)
        assert [session.kind for session in repo.list_sessions()] == [SessionKind.IMPORT]
        assert [op.state for op in repo.operations(imported.id)] == [OpState.DONE]
        for kind in SessionKind:  # none was lost from the triggers
            repo.create_session(kind)
        session = repo.create_session(SessionKind.RETAG)
        for action in OpAction:
            repo.add_operation(session.id, NewOperation(action, "x", Path("c")))
        added = repo.add_operation(session.id, NewOperation(OpAction.RETAG, "retag", Path("d")))
        repo.finish_operation(added.id, OpState.DONE)
        assert repo.latest_undoable() == repo.get_session(session.id)
        for statement in (
            "UPDATE op_sessions SET kind = 'export'",
            "UPDATE operations SET action = 'delete'",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="unknown"):
                db.execute(statement)
    assert len(list((folder / BACKUP_FOLDER).iterdir())) == 1
