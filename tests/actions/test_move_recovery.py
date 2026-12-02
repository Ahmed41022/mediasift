"""Crash injection at every logged step of organizing and of its undo, then recovery, then undo.

A crash is a BaseException raised from a hooked point; nothing in MediaSift may catch it. The
library is closed and opened again before recovery, as after a restart. Each crash hits the
second of three files, so the first is done and the third never reached.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.actions import undo as undo_module
from mediasift.core.errors import SafetyError
from mediasift.core.types import FileStatus
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionState
from tests.actions.move_kit import Files, MoveWorld, temp_copies
from tests.actions.test_plan_world import Crash, stored_files

RELS = ["camera/a.jpg", "camera/b.jpg", "phone/c.jpg"]
Hook = Callable[[MoveWorld, pytest.MonkeyPatch], None]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MoveWorld]:
    made = MoveWorld(tmp_path)
    yield made
    made.close()


def prepared(world: MoveWorld) -> tuple[Files, dict[str, int]]:
    for number, rel in enumerate(RELS):
        world.write(rel, f"picture {number}".encode())
    world.scan()
    return world.files(), world.ids()


def patch(
    monkeypatch: pytest.MonkeyPatch,
    owner: object,
    name: str,
    *,
    call: int = 2,
    after: bool = False,
    when: Callable[..., bool] = lambda *args, **kwargs: True,
) -> None:
    """Crash on the ``call``-th matching call of ``owner.name``, before or after it runs."""
    real = getattr(owner, name)
    calls: list[int] = []

    def hooked(*args: object, **kwargs: object) -> object:
        if not when(*args, **kwargs):
            return real(*args, **kwargs)
        calls.append(1)
        if len(calls) == call and not after:
            raise Crash
        result = real(*args, **kwargs)
        if len(calls) == call:
            raise Crash
        return result

    monkeypatch.setattr(owner, name, hooked)


def on_second(action: Callable[[], None]) -> Callable[..., None]:
    calls: list[int] = []

    def hook(*_: object) -> None:
        calls.append(1)
        if len(calls) == 2:
            action()

    return hook


def crash() -> None:
    raise Crash


def is_temp(src: object, *_: object) -> bool:
    return isinstance(src, Path) and fsops.is_temp_name(src.name)


def done_states(world: MoveWorld, state: OpState) -> Callable[..., bool]:
    def when(self: object, op_id: int, new_state: OpState, **_: object) -> bool:
        return new_state is state

    return when


def crash_and_restart(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch, hook: Hook, *, copy: bool
) -> None:
    hook(world, monkeypatch)
    with pytest.raises(Crash):
        world.organize(copy=copy)
    monkeypatch.undo()
    world.backend.before_remove = world.backend.after_remove = None
    world.reopen()


def index_follows_the_log(world: MoveWorld, ids: dict[str, int]) -> None:
    """Each file's row is where the file is: moved, or still at its old place."""
    rows = FilesRepo(world.db).get_many(ids.values())
    for rel, file_id in ids.items():
        record = rows[file_id]
        assert record.status is FileStatus.PRESENT
        assert record.path.exists(), rel
        if record.path != world.path(rel):
            assert not world.path(rel).exists()


# --- organizing on one volume ---------------------------------------------------------


def _rename_before_move(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "move_no_replace")


def _rename_after_move(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "move_no_replace", after=True)


def _logging_done(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, OpLogRepo, "finish_operation", when=done_states(world, OpState.DONE))


def _updating_the_index(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, FilesRepo, "move")


RENAME_CRASHES: dict[str, tuple[Hook, list[tuple[OpAction, OpState]]]] = {
    "after_pending_before_move": (_rename_before_move, [(OpAction.MOVE, OpState.FAILED)]),
    "after_move": (_rename_after_move, [(OpAction.MOVE, OpState.DONE)]),
    "while_logging_done": (_logging_done, [(OpAction.MOVE, OpState.DONE)]),
    "while_updating_the_index": (_updating_the_index, [(OpAction.MOVE, OpState.DONE)]),
}


@pytest.mark.parametrize("point", sorted(RENAME_CRASHES))
def test_crash_while_renaming_is_recovered_and_undoable(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    before, ids = prepared(world)
    hook, settled = RENAME_CRASHES[point]
    crash_and_restart(world, monkeypatch, hook, copy=False)

    report = world.recover()
    assert [(s.action, s.state) for s in report.settled] == settled
    assert len(report.sessions) == 1
    assert OpLogRepo(world.db).get_session(report.sessions[0]).state is SessionState.PARTIAL
    index_follows_the_log(world, ids)
    assert world.path("phone/c.jpg").exists()  # never reached
    assert world.recover().settled == ()  # settled once and for all

    world.undo()
    assert world.files() == before and world.ids() == ids


# --- organizing to another volume -----------------------------------------------------


def _before_copy(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "copy_verified")


def _while_copying(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "write_all")


def _after_verifying(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "_read_back", after=True)


def _after_copy_in_place(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, fsops, "move_no_replace", after=True, when=is_temp)


def _logging_copy_done(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    # DONE is logged twice per file (copy, original): the third is the second file's copy.
    when = done_states(world, OpState.DONE)
    patch(monkeypatch, OpLogRepo, "finish_operation", call=3, when=when)


def _before_original_goes(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.backend.before_remove = on_second(crash)


def _after_original_went(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.backend.after_remove = on_second(crash)


COPY = OpAction.COPY
REMOVE = OpAction.REMOVE
COPY_CRASHES: dict[str, tuple[Hook, list[tuple[OpAction, OpState]]]] = {
    "before_copy": (_before_copy, [(COPY, OpState.FAILED)]),
    "while_copying": (_while_copying, [(COPY, OpState.FAILED)]),
    "after_verifying": (_after_verifying, [(COPY, OpState.FAILED)]),
    "after_copy_in_place": (_after_copy_in_place, [(COPY, OpState.DONE)]),
    "while_logging_copy_done": (_logging_copy_done, [(COPY, OpState.DONE)]),
    "before_original_goes": (_before_original_goes, [(REMOVE, OpState.FAILED)]),
    "after_original_went": (_after_original_went, [(REMOVE, OpState.DONE)]),
    "while_updating_the_index": (_updating_the_index, [(REMOVE, OpState.DONE)]),
}


@pytest.mark.parametrize("point", sorted(COPY_CRASHES))
def test_crash_while_copying_is_recovered_and_undoable(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    before, ids = prepared(world)
    hook, settled = COPY_CRASHES[point]
    crash_and_restart(world, monkeypatch, hook, copy=True)

    report = world.recover()
    assert [(s.action, s.state) for s in report.settled] == settled
    assert temp_copies(world.folder) == []
    index_follows_the_log(world, ids)
    assert world.path("camera/b.jpg").exists() or world.path("sorted/2020/b.jpg").exists()
    assert world.path("phone/c.jpg").exists()
    assert world.recover().settled == ()

    world.undo()
    assert world.files() == before and world.ids() == ids
    # Every copy that was in place went to the quarantine; none is left in the target.
    copies = [op for op in world.all_operations() if op.action is OpAction.COPY]
    undone = [op for op in copies if op.state is OpState.UNDONE]
    assert {op.state for op in copies} <= {OpState.UNDONE, OpState.FAILED}
    in_quarantine = [p for p in stored_files(world.root()) if "sorted" in p.parts]
    assert len(in_quarantine) == len(undone) >= 1


# --- crashes while undoing ------------------------------------------------------------


def _undo_before_move_back(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, undo_module, "return_moved")


def _undo_after_move_back(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, undo_module, "return_moved", after=True)


def _undo_before_copy_goes(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.backend.before_remove = on_second(crash)


def _undo_after_copy_went(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.backend.after_remove = on_second(crash)


UNDO_CRASHES: dict[str, tuple[Hook, bool, tuple[OpAction, OpState]]] = {
    "before_moving_back": (_undo_before_move_back, False, (OpAction.RESTORE, OpState.FAILED)),
    "after_moving_back": (_undo_after_move_back, False, (OpAction.RESTORE, OpState.DONE)),
    "before_the_copy_goes": (_undo_before_copy_goes, True, (REMOVE, OpState.FAILED)),
    "after_the_copy_went": (_undo_after_copy_went, True, (REMOVE, OpState.DONE)),
}


@pytest.mark.parametrize("point", sorted(UNDO_CRASHES))
def test_crash_while_undoing_is_recovered_and_undo_finishes(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    before, ids = prepared(world)
    hook, copy, settled = UNDO_CRASHES[point]
    world.organize(copy=copy)
    hook(world, monkeypatch)
    with pytest.raises(Crash):
        world.undo()
    monkeypatch.undo()
    world.backend.before_remove = world.backend.after_remove = None
    world.reopen()

    report = world.recover()
    assert [(s.action, s.state) for s in report.settled] == [settled]
    index_follows_the_log(world, ids)
    repo = OpLogRepo(world.db)
    organize_session = repo.list_sessions()[-1]
    assert organize_session.state is SessionState.PARTIALLY_UNDONE
    world.undo()
    assert repo.get_session(organize_session.id).state is SessionState.UNDONE
    assert world.files() == before and world.ids() == ids
    assert temp_copies(world.folder) == []


# --- ambiguous cases are left to a person ---------------------------------------------


def test_moved_file_at_both_places_needs_attention(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _rename_after_move, copy=False)
    os.link(world.path("sorted/2020/b.jpg"), world.path("camera/b.jpg"))
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert world.path("sorted/2020/b.jpg").exists() and world.path("camera/b.jpg").exists()


def test_moved_file_at_neither_place_needs_attention(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _rename_after_move, copy=False)
    aside = world.folder / "elsewhere.jpg"
    os.rename(world.path("sorted/2020/b.jpg"), aside)
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION and aside.exists()


def test_a_copy_with_other_content_needs_attention(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _after_copy_in_place, copy=True)
    world.path("sorted/2020/b.jpg").write_bytes(b"PICTURE 1")
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert world.path("sorted/2020/b.jpg").read_bytes() == b"PICTURE 1"
    assert world.path("camera/b.jpg").read_bytes() == b"picture 1"


def test_a_temporary_copy_beside_a_file_in_place_needs_attention(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _after_verifying, copy=True)
    world.write("sorted/2020/b.jpg", b"picture 1")
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert len(temp_copies(world.folder)) == 1  # untouched


def test_an_original_changed_after_a_crash_needs_attention(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared(world)
    crash_and_restart(world, monkeypatch, _after_verifying, copy=True)
    world.write("camera/b.jpg", b"PICTURE 1")
    [settled] = world.recover().settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert len(temp_copies(world.folder)) == 1
    assert world.path("camera/b.jpg").read_bytes() == b"PICTURE 1"


def test_undo_waits_for_recovery(world: MoveWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    prepared(world)
    _rename_after_move(world, monkeypatch)
    with pytest.raises(Crash):
        world.organize()
    monkeypatch.undo()
    with pytest.raises(SafetyError) as caught:
        world.undo()
    assert caught.value.code == "pending"
