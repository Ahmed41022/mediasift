"""Undo: everything comes back, nothing is overwritten, outside changes are reported."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.actions.backends.base import RestoredFile
from mediasift.actions.undo import undo
from mediasift.core.errors import LibraryError, SafetyError
from mediasift.core.types import FileStatus
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionState
from mediasift.jobs.context import JobContext
from tests.actions.test_plan_world import World, stored_files


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


def applied(world: World, count: int = 3) -> tuple[list[str], int]:
    rels = ["keep.jpg", *(f"dir/copy{n}.jpg" for n in range(1, count))]
    for rel in rels:
        world.write(rel, b"same content")
    world.write("other/solo.jpg", b"alone")
    world.index()
    world.keep_first(*rels)
    report = world.apply()
    assert report.session_id is not None and len(report.done) == count - 1
    return rels, report.session_id


def test_undo_restores_everything_and_a_rescan_finds_the_same_ids(world: World) -> None:
    rels = ["keep.jpg", "dir/copy1.jpg", "dir/sub/copy2.jpg", "صورة/نسخة.jpg"]
    for rel in rels:
        world.write(rel, b"same content")
    world.index()
    ids = {rel: world.record(rel).id for rel in rels}
    world.keep_first(*rels)
    before = world.snapshot()
    report = world.apply()
    assert len(report.done) == 3
    undone = world.undo()
    assert undone.state is SessionState.DONE and len(undone.restored) == 3
    assert undone.renamed == []
    assert world.snapshot() == before
    assert stored_files(world.root()) == []
    files = FilesRepo(world.db)
    assert all(files.get(i).status is FileStatus.PRESENT for i in ids.values())
    scan = world.scan()
    assert (scan.new, scan.changed, scan.missing, scan.moved) == (0, 0, 0, 0)
    assert {rel: world.record(rel).id for rel in rels} == ids
    assert all(world.record(rel).status is FileStatus.PRESENT for rel in rels)


def test_undo_logs_its_own_session_linked_to_the_removals(world: World) -> None:
    _, session_id = applied(world)
    report = world.undo()
    assert report.undone_session == session_id
    repo = OpLogRepo(world.db)
    removals = repo.operations(session_id)
    restores = repo.operations(report.session_id)
    assert all(op.state is OpState.UNDONE for op in removals)
    assert all(op.action is OpAction.RESTORE and op.state is OpState.DONE for op in restores)
    # Newest first.
    assert [op.detail["undo_of"] for op in restores] == [op.id for op in reversed(removals)]
    assert repo.get_session(session_id).state is SessionState.UNDONE
    assert repo.get_session(report.session_id).summary["undo_of"] == session_id


def test_undo_when_the_original_path_is_taken_restores_beside(world: World) -> None:
    _, _ = applied(world, count=2)
    world.write("dir/copy1.jpg", b"newcomer")
    report = world.undo()
    [result] = report.renamed
    assert result.restored is not None
    assert result.restored.name == "copy1 (restored 1).jpg"
    assert result.restored.read_bytes() == b"same content"
    assert world.path("dir/copy1.jpg").read_bytes() == b"newcomer"
    record = FilesRepo(world.db).get(result.file_id or 0)
    assert record.status is FileStatus.PRESENT
    assert record.rel_path == Path("dir/copy1 (restored 1).jpg")


def test_undo_recreates_a_deleted_parent_folder(world: World) -> None:
    _, _ = applied(world)
    shutil.rmtree(world.path("dir"))
    report = world.undo()
    assert len(report.restored) == 2
    assert world.path("dir/copy1.jpg").read_bytes() == b"same content"
    assert world.path("dir/copy2.jpg").read_bytes() == b"same content"


@pytest.mark.parametrize(
    ("damage", "code"),
    [("delete", "stored_missing"), ("change", "stored_changed")],
)
def test_undo_reports_a_stored_file_that_is_gone_or_changed(
    world: World, damage: str, code: str
) -> None:
    _, session_id = applied(world)
    [first, second] = stored_files(world.root())
    if damage == "delete":
        os.unlink(first)
    else:
        stat = first.stat()
        first.write_bytes(b"SAME CONTENT")
        os.utime(first, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    report = world.undo()
    assert [r.code for r in report.needs_attention] == [code]
    assert len(report.restored) == 1
    assert report.state is SessionState.PARTIAL
    if damage == "change":
        assert first.read_bytes() == b"SAME CONTENT"  # left where it is, for a person
    repo = OpLogRepo(world.db)
    assert repo.get_session(session_id).state is SessionState.PARTIALLY_UNDONE
    assert not second.exists()
    # Running it again only retries the damaged one, and reports it again.
    again = world.undo(session_id)
    assert [r.code for r in again.results] == [code]


def test_undo_partially_then_resumed(world: World) -> None:
    rels, session_id = applied(world, count=4)
    job = JobContext()
    count: list[RestoredFile] = []

    def stop_after_one(restored: RestoredFile) -> None:
        count.append(restored)
        job.cancel.cancel()

    world.backend.after_restore = stop_after_one
    first = world.undo(job=job)
    assert first.state is SessionState.CANCELLED and len(first.restored) == 1
    repo = OpLogRepo(world.db)
    assert repo.get_session(session_id).state is SessionState.PARTIALLY_UNDONE
    world.backend.after_restore = None
    second = world.undo()
    assert second.undone_session == session_id
    assert len(second.restored) == 2
    assert all(world.path(rel).read_bytes() == b"same content" for rel in rels)
    assert repo.get_session(session_id).state is SessionState.UNDONE
    with pytest.raises(SafetyError) as caught:
        world.undo(session_id)
    assert caught.value.code == "nothing_to_undo"


def test_undo_picks_the_latest_session_with_anything_left(world: World) -> None:
    world.write("a.jpg", b"one")
    world.write("a2.jpg", b"one")
    world.write("b.jpg", b"two")
    world.write("b2.jpg", b"two")
    world.index()
    world.keep_first("a.jpg", "a2.jpg")
    first = world.apply()
    world.keep_first("b.jpg", "b2.jpg")
    second = world.apply()
    assert world.undo().undone_session == second.session_id
    assert world.undo().undone_session == first.session_id
    with pytest.raises(SafetyError) as caught:
        world.undo()
    assert caught.value.code == "nothing_to_undo"


def test_undo_of_an_undo_is_refused(world: World) -> None:
    applied(world)
    report = world.undo()
    with pytest.raises(SafetyError) as caught:
        world.undo(report.session_id)
    assert caught.value.code == "undo_of_undo"


def test_undo_refuses_a_read_only_library(world: World) -> None:
    _, session_id = applied(world)
    with (
        Database.open(world.folder / "library", write=False) as reader,
        pytest.raises(LibraryError),
    ):
        undo(reader, session_id)
    assert not world.path("dir/copy1.jpg").exists()


def test_undo_in_a_read_only_root_is_skipped_and_can_be_retried(world: World) -> None:
    from mediasift.db.roots import RootsRepo

    _, session_id = applied(world)
    roots = RootsRepo(world.db)
    roots.set_read_only(world.root().id, True)
    report = world.undo()
    assert [r.code for r in report.with_state(OpState.SKIPPED)] == ["root_read_only"] * 2
    assert report.state is SessionState.FAILED
    roots.set_read_only(world.root().id, False)
    assert len(world.undo(session_id).restored) == 2
