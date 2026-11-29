"""Crash injection at every step of apply and undo, then recovery, then undo.

A crash is a BaseException raised from a hooked point; nothing in MediaSift may catch it. The
library is closed and opened again before ``recover``, as after a restart.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import manifest as manifest_module
from mediasift.actions.backends.base import RemovalRequest, StoredFile
from mediasift.actions.manifest import ManifestEntry
from mediasift.actions.recovery import recover
from mediasift.core.errors import LibraryError, SafetyError
from mediasift.core.types import FileStatus
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionState
from tests.actions.test_plan_world import Crash, Snapshot, World, stored_files

RELS = ["keep.jpg", "dir/copy1.jpg", "dir/copy2.jpg", "dir/copy3.jpg"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


def prepared(world: World) -> Snapshot:
    for rel in RELS:
        world.write(rel, b"same content")
    world.index()
    world.keep_first(*RELS)
    return world.snapshot()


def on_second(action: Callable[[], None]) -> Callable[..., None]:
    """A hook that runs ``action`` on its second call."""
    calls: list[int] = []

    def hook(*_: object) -> None:
        calls.append(1)
        if len(calls) == 2:
            action()

    return hook


def crash() -> None:
    raise Crash


def states(world: World, action: OpAction = OpAction.REMOVE) -> list[OpState]:
    rows = world.db.execute(
        "SELECT state FROM operations WHERE action = ? ORDER BY id", (action.value,)
    ).fetchall()
    return [OpState(row[0]) for row in rows]


# --- crashes while removing ---------------------------------------------------------


def _before_move(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.backend.before_remove = on_second(crash)


def _after_move(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.backend.after_remove = on_second(crash)


def _while_logging_done(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    real = OpLogRepo.finish_operation
    calls: list[int] = []

    def finish(self: OpLogRepo, op_id: int, state: OpState, **kwargs: object) -> object:
        if state is OpState.DONE:
            calls.append(1)
            if len(calls) == 2:
                raise Crash
        return real(self, op_id, state, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(OpLogRepo, "finish_operation", finish)


def _while_updating_the_index(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    real = FilesRepo.set_status
    calls: list[int] = []

    def set_status(self: FilesRepo, ids: object, status: FileStatus) -> int:
        calls.append(1)
        if len(calls) == 2:
            raise Crash
        return real(self, ids, status)  # type: ignore[arg-type]

    monkeypatch.setattr(FilesRepo, "set_status", set_status)


def _after_done_before_manifest(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    real = manifest_module.append
    calls: list[int] = []

    def append(path: Path, entry: ManifestEntry) -> None:
        if entry.event == "done":
            calls.append(1)
            if len(calls) == 2:
                raise Crash
        real(path, entry)

    monkeypatch.setattr(manifest_module, "append", append)


# point -> (hook, how recovery settles the second item)
REMOVE_CRASHES: dict[str, tuple[Callable[[World, pytest.MonkeyPatch], None], OpState | None]] = {
    "after_pending_before_move": (_before_move, OpState.FAILED),
    "after_move": (_after_move, OpState.DONE),
    "while_logging_done": (_while_logging_done, OpState.DONE),
    "while_updating_the_index": (_while_updating_the_index, OpState.DONE),
    "after_done_before_manifest": (_after_done_before_manifest, None),
}


@pytest.mark.parametrize("point", sorted(REMOVE_CRASHES))
def test_crash_while_removing_is_recovered_and_undoable(
    world: World, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    before = prepared(world)
    hook, settled_as = REMOVE_CRASHES[point]
    hook(world, monkeypatch)
    with pytest.raises(Crash):
        world.apply()
    monkeypatch.undo()
    world.backend.before_remove = world.backend.after_remove = None
    world.reopen()

    report = recover(world.db)
    # None: the outcome was committed before the crash, so nothing is left to settle.
    assert states(world) == [OpState.DONE, settled_as or OpState.DONE]
    assert [s.state for s in report.settled] == ([] if settled_as is None else [settled_as])
    assert len(report.sessions) == 1
    session = OpLogRepo(world.db).get_session(report.sessions[0])
    assert session.state is SessionState.PARTIAL
    files = FilesRepo(world.db)
    for op in OpLogRepo(world.db).operations(session.id):
        moved = op.state is OpState.DONE
        assert files.get(op.file_id or 0).status is (
            FileStatus.MISSING if moved else FileStatus.PRESENT
        )
        assert op.src.exists() is not moved
    assert world.path("dir/copy3.jpg").exists()  # never reached
    assert recover(world.db).settled == ()  # settled once and for all

    world.undo()
    assert world.snapshot() == before
    assert stored_files(world.root()) == []


# --- crashes while undoing ----------------------------------------------------------


def _before_restore(world: World) -> None:
    world.backend.before_restore = on_second(crash)


def _after_restore(world: World) -> None:
    world.backend.after_restore = on_second(crash)


UNDO_CRASHES: dict[str, tuple[Callable[[World], None], OpState]] = {
    "before_restore": (_before_restore, OpState.FAILED),
    "after_restore": (_after_restore, OpState.DONE),
}


@pytest.mark.parametrize("point", sorted(UNDO_CRASHES))
def test_crash_while_undoing_is_recovered_and_undo_finishes(world: World, point: str) -> None:
    before = prepared(world)
    world.apply()
    hook, settled_as = UNDO_CRASHES[point]
    hook(world)
    with pytest.raises(Crash):
        world.undo()
    world.backend.before_restore = world.backend.after_restore = None
    world.reopen()

    report = recover(world.db)
    assert [(s.action, s.state) for s in report.settled] == [(OpAction.RESTORE, settled_as)]
    restored = states(world, OpAction.RESTORE)
    assert restored == [OpState.DONE, settled_as]
    world.undo()
    assert world.snapshot() == before
    assert all(state is OpState.UNDONE for state in states(world))
    assert all(world.record(rel).status is FileStatus.PRESENT for rel in RELS)


def test_undo_waits_for_recovery(world: World) -> None:
    prepared(world)
    world.backend.after_remove = on_second(crash)
    with pytest.raises(Crash):
        world.apply()
    world.backend.after_remove = None
    with pytest.raises(SafetyError) as caught:
        world.undo()
    assert caught.value.code == "pending"


# --- ambiguous cases are left to a person -------------------------------------------


def crashed_after_move(world: World) -> StoredFile:
    """Apply until the second file was moved, then crash. Return where it went."""
    prepared(world)
    moved: list[StoredFile] = []

    def note_and_crash(stored: StoredFile) -> None:
        moved.append(stored)
        if len(moved) == 2:
            raise Crash

    world.backend.after_remove = note_and_crash
    with pytest.raises(Crash):
        world.apply()
    world.backend.after_remove = None
    world.reopen()
    return moved[1]


def test_file_at_both_places_needs_attention_and_is_left_alone(world: World) -> None:
    stored = crashed_after_move(world)
    original = world.path("dir/copy2.jpg")
    os.link(stored.dst, original)
    [settled] = recover(world.db).settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert original.exists() and stored.dst.exists()


def test_file_at_neither_place_needs_attention(world: World) -> None:
    stored = crashed_after_move(world)
    aside = world.folder / "elsewhere.jpg"
    os.rename(stored.dst, aside)
    [settled] = recover(world.db).settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert aside.exists()


def test_stored_file_with_other_content_needs_attention(world: World) -> None:
    stored = crashed_after_move(world)
    st = stored.dst.stat()
    stored.dst.write_bytes(b"SAME CONTENT")
    os.utime(stored.dst, ns=(st.st_atime_ns, st.st_mtime_ns))
    [settled] = recover(world.db).settled
    assert settled.state is OpState.NEEDS_ATTENTION
    assert stored.dst.read_bytes() == b"SAME CONTENT"


def test_file_at_the_source_is_hashed_before_it_counts_as_untouched(world: World) -> None:
    prepared(world)

    def crash_on_second(request: RemovalRequest) -> None:
        if request.planned.src.name == "copy2.jpg":
            path = request.planned.src
            st = path.stat()
            # Same file number, size and time, other bytes: not the file that was checked.
            with open(path, "r+b") as file:
                file.write(b"X")
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            raise Crash

    world.backend.before_remove = crash_on_second
    with pytest.raises(Crash):
        world.apply()
    world.backend.before_remove = None
    world.reopen()
    [settled] = recover(world.db).settled
    assert settled.state is OpState.NEEDS_ATTENTION


def test_recover_on_a_clean_library_does_nothing(world: World) -> None:
    prepared(world)
    world.apply()
    report = recover(world.db)
    assert report.settled == () and report.sessions == ()


def test_recover_refuses_a_read_only_library(world: World) -> None:
    prepared(world)
    with (
        Database.open(world.folder / "library", write=False) as reader,
        pytest.raises(LibraryError),
    ):
        recover(reader)
