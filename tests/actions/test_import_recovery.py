"""Crash injection at every logged step of an import and of its undo, then recovery and resume.

A crash is a BaseException raised from a hooked point; nothing in MediaSift may catch it. The
library is closed and opened again before recovery, as after a restart. Each crash hits the
second of three files, so the first is done and the third never reached. Running the import
again afterwards must copy each file exactly once, and undo must leave the target as before.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.core.errors import SafetyError
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionKind, SessionState
from tests.actions.import_kit import ImportWorld
from tests.actions.move_kit import temp_copies
from tests.actions.test_move_recovery import done_states, is_temp, patch
from tests.actions.test_plan_world import Crash, stored_files

RELS = ["a.jpg", "b.jpg", "c.jpg"]
NAMES = ["2020/a.jpg", "2020/b.jpg", "2020/c.jpg"]
Hook = Callable[[ImportWorld, pytest.MonkeyPatch], None]

IMPORT, REMOVE = OpAction.IMPORT, OpAction.REMOVE


@pytest.fixture
def world(tmp_path: Path) -> Iterator[ImportWorld]:
    made = ImportWorld(tmp_path)
    yield made
    made.close()


def prepared(world: ImportWorld) -> None:
    for number, rel in enumerate(RELS):
        world.put(rel, f"picture {number}".encode())
    world.root()


def crash_and_restart(world: ImportWorld, monkeypatch: pytest.MonkeyPatch, hook: Hook) -> None:
    hook(world, monkeypatch)
    with pytest.raises(Crash):
        world.run_import()
    monkeypatch.undo()
    world.reopen()


def present_rows(world: ImportWorld) -> dict[str, int]:
    """Index rows of the target's root that are present, by path below the target."""
    rows = FilesRepo(world.db).iter_root(world.root().id)
    target = world.target()
    return {
        record.path.relative_to(target).as_posix(): record.id
        for record in rows
        if record.status.value == "present"
    }


def _before_copy(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "copy_verified")


def _while_copying(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "write_all")


def _after_verifying(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "_read_back", after=True)


def _after_copy_in_place(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "move_no_replace", after=True, when=is_temp)


def _logging_done(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, OpLogRepo, "finish_operation", when=done_states(world, OpState.DONE))


def _indexing(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, FilesRepo, "add_new")


CRASHES: dict[str, tuple[Hook, OpState]] = {
    "before_copy": (_before_copy, OpState.FAILED),
    "while_copying": (_while_copying, OpState.FAILED),
    "after_verifying": (_after_verifying, OpState.FAILED),
    "after_copy_in_place": (_after_copy_in_place, OpState.DONE),
    "while_logging_done": (_logging_done, OpState.DONE),
    "while_indexing": (_indexing, OpState.DONE),
}


@pytest.mark.parametrize("point", sorted(CRASHES))
def test_crash_while_importing_is_recovered_resumed_and_undone(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    prepared(world)
    card, library = world.card_snapshot(), world.files()
    hook, settled = CRASHES[point]
    crash_and_restart(world, monkeypatch, hook)

    report = world.recover()
    assert [(s.action, s.state) for s in report.settled] == [(IMPORT, settled)]
    [session] = report.sessions
    assert OpLogRepo(world.db).get_session(session).state is SessionState.PARTIAL
    assert temp_copies(world.folder) == []
    in_place = sorted(world.target_files())
    assert in_place == (NAMES[:2] if settled is OpState.DONE else NAMES[:1])
    assert sorted(present_rows(world)) == in_place  # every copy in place is indexed
    assert world.recover().settled == ()  # settled once and for all

    resumed = world.run_import()  # what is in place is known content now
    assert len(resumed.done) == 3 - len(in_place)
    assert sorted(world.target_files()) == NAMES
    assert sorted(present_rows(world)) == NAMES
    assert world.card_snapshot() == card

    world.undo()  # the resumed import
    world.undo()  # the interrupted one
    assert world.files() == library and present_rows(world) == {}
    assert world.card_snapshot() == card
    in_quarantine = [p.name for p in stored_files(world.root())]
    assert sorted(in_quarantine) == ["a.jpg", "b.jpg", "c.jpg"]


# --- crashes while undoing ------------------------------------------------------------


def _undo_before_move(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "move_no_replace")


def _undo_after_move(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "move_no_replace", after=True)


def _undo_logging_done(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, OpLogRepo, "finish_operation", when=done_states(world, OpState.DONE))


UNDO_CRASHES: dict[str, tuple[Hook, OpState]] = {
    "before_the_move": (_undo_before_move, OpState.FAILED),
    "after_the_move": (_undo_after_move, OpState.DONE),
    "while_logging_done": (_undo_logging_done, OpState.DONE),
}


@pytest.mark.parametrize("point", sorted(UNDO_CRASHES))
def test_crash_while_undoing_an_import_is_recovered_and_undo_finishes(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    prepared(world)
    card, library = world.card_snapshot(), world.files()
    report = world.run_import()
    hook, settled = UNDO_CRASHES[point]
    hook(world, monkeypatch)
    with pytest.raises(Crash):
        world.undo()
    monkeypatch.undo()
    world.reopen()

    recovered = world.recover()
    assert [(s.action, s.state) for s in recovered.settled] == [(REMOVE, settled)]
    repo = OpLogRepo(world.db)
    assert report.session_id is not None
    assert repo.get_session(report.session_id).state is SessionState.PARTIALLY_UNDONE
    gone = 2 if settled is OpState.DONE else 1  # newest first: c, then b
    assert sorted(present_rows(world)) == NAMES[: 3 - gone]
    world.undo()
    assert repo.get_session(report.session_id).state is SessionState.UNDONE
    assert world.files() == library and present_rows(world) == {}
    assert world.card_snapshot() == card


def test_a_temporary_copy_beside_a_file_in_place_needs_attention(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _after_verifying)
    world.write("sorted/2020/b.jpg", b"picture 1")
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert len(temp_copies(world.folder)) == 1  # untouched


def test_another_file_at_the_destination_needs_attention(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _after_copy_in_place)
    world.path("sorted/2020/b.jpg").write_bytes(b"PICTURE 1")
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert world.path("sorted/2020/b.jpg").read_bytes() == b"PICTURE 1"


def test_recovery_does_not_need_the_card(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _after_copy_in_place)
    world.card().rename(world.folder / "unplugged")
    [settled] = world.recover().settled
    assert settled.state is OpState.DONE


def test_undo_waits_for_recovery(world: ImportWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    prepared(world)
    _after_copy_in_place(world, monkeypatch)
    with pytest.raises(Crash):
        world.run_import()
    monkeypatch.undo()
    with pytest.raises(SafetyError) as caught:
        world.undo()
    assert caught.value.code == "pending"
    sessions = OpLogRepo(world.db).list_sessions(SessionKind.IMPORT)
    assert [s.state for s in sessions] == [SessionState.RUNNING]
