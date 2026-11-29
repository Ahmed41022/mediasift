"""The executor: checks as late as possible, logs first, skips what changed, can be cancelled."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.actions.backends.base import RemovalRequest
from mediasift.actions.executor import execute, item_codes
from mediasift.core.errors import ActionError, LibraryError
from mediasift.core.types import FileStatus
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpState, SessionState
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from tests.actions.conftest import make_symlink, set_read_only
from tests.actions.test_plan_world import MTIME, World, stored_files

WINDOWS = sys.platform == "win32"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


def copies(world: World, count: int = 3, data: bytes = b"same content") -> list[str]:
    rels = ["keep.jpg", *(f"dir/copy{n}.jpg" for n in range(1, count))]
    for rel in rels:
        world.write(rel, data)
    world.index()
    world.keep_first(*rels)
    return rels


# --- applying -----------------------------------------------------------------------


def test_apply_quarantines_logs_and_updates_the_index(world: World) -> None:
    rels = copies(world)
    plan = world.plan()
    report = world.apply(plan)
    assert report.state is SessionState.DONE
    assert len(report.done) == 2 and report.bytes_freed == plan.bytes_freed
    assert world.path("keep.jpg").exists()
    files = FilesRepo(world.db)
    for rel, result in zip(rels[1:], report.done, strict=True):
        assert not world.path(rel).exists()
        assert result.stored is not None and result.stored.read_bytes() == b"same content"
        assert files.get(result.file_id).status is FileStatus.MISSING
    assert files.get(world.record("keep.jpg").id).status is FileStatus.PRESENT
    assert report.session_id is not None
    ops = world.operations(report.session_id)
    assert [op.state for op in ops] == [OpState.DONE, OpState.DONE]
    assert [op.seq for op in ops] == [1, 2]
    for op in ops:
        assert op.full_hash is not None and op.signature is not None
        assert op.keeper_path == world.path("keep.jpg")
        assert op.dst is not None and op.dst.read_bytes() == b"same content"


def test_empty_plan_opens_no_session(world: World) -> None:
    world.write("a.jpg")
    world.index()
    report = world.apply()
    assert report.session_id is None and report.results == ()
    assert world.count_rows("op_sessions") == 0


def test_executor_refuses_a_read_only_library(world: World) -> None:
    copies(world)
    plan = world.plan()
    with (
        Database.open(world.folder / "library", write=False) as reader,
        pytest.raises(LibraryError),
    ):
        execute(reader, plan)
    assert world.path("dir/copy1.jpg").exists()
    assert world.count_rows("operations") == 0


# --- changed since the scan ---------------------------------------------------------


def _same_size_other_content(world: World) -> None:
    world.write("dir/copy1.jpg", b"SAME CONTENT")


def _grown(world: World) -> None:
    with open(world.path("dir/copy1.jpg"), "ab") as file:
        file.write(b"!")


def _rewritten_keeping_time(world: World) -> None:
    path = world.path("dir/copy1.jpg")
    with open(path, "r+b") as file:
        file.write(b"X")
    os.utime(path, ns=(MTIME, MTIME))


def _replaced(world: World) -> None:
    # Same bytes, size and time, but another file. It is made before the old one goes, so
    # that file systems which reuse a freed inode at once (ext4) cannot give it the same one.
    newcomer = world.write("dir/newcomer.tmp", b"same content")
    path = world.path("dir/copy1.jpg")
    os.unlink(path)
    os.rename(newcomer, path)


def _symlink(world: World) -> None:
    path = world.path("dir/copy1.jpg")
    os.unlink(path)
    make_symlink(path, world.path("keep.jpg"))


def _deleted(world: World) -> None:
    os.unlink(world.path("dir/copy1.jpg"))


def _keeper_changed(world: World) -> None:
    world.write("keep.jpg", b"SAME CONTENT")


def _keeper_deleted(world: World) -> None:
    os.unlink(world.path("keep.jpg"))


def _keeper_now_a_link_of_the_item(world: World) -> None:
    os.unlink(world.path("keep.jpg"))
    os.link(world.path("dir/copy1.jpg"), world.path("keep.jpg"))


CHANGES: dict[str, tuple[Callable[[World], None], str]] = {
    "content": (_same_size_other_content, "content_changed"),
    "size": (_grown, "changed"),
    "rewrite_keeping_time": (_rewritten_keeping_time, "content_changed"),
    "replaced": (_replaced, "changed"),
    "symlink": (_symlink, "is_link"),
    "deleted": (_deleted, "missing"),
    "keeper_changed": (_keeper_changed, "keeper_changed"),
    "keeper_deleted": (_keeper_deleted, "keeper_missing"),
    "keeper_hard_link": (_keeper_now_a_link_of_the_item, "keeper_same_file"),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_changed_since_scan_is_skipped_and_nothing_moves(world: World, change: str) -> None:
    copies(world, count=2)
    plan = world.plan()
    make_change, code = CHANGES[change]
    make_change(world)
    before = world.snapshot()
    report = world.apply(plan)
    assert item_codes(report) == {world.record("dir/copy1.jpg").id: code}
    assert report.done == []
    assert world.snapshot() == before
    assert stored_files(world.root()) == []
    assert report.session_id is not None
    [op] = world.operations(report.session_id)
    assert op.state is OpState.SKIPPED and op.detail["code"] == code
    assert FilesRepo(world.db).get(op.file_id or 0).status is FileStatus.PRESENT


def test_changed_since_scan_skips_only_that_file(world: World) -> None:
    copies(world, count=3)
    plan = world.plan()
    _same_size_other_content(world)
    report = world.apply(plan)
    assert report.state is SessionState.PARTIAL
    assert [r.path.name for r in report.done] == ["copy2.jpg"]
    assert [r.code for r in report.skipped] == ["content_changed"]
    assert world.path("dir/copy1.jpg").exists()


# --- read-only targets --------------------------------------------------------------


def test_read_only_file_attribute_is_skipped(world: World) -> None:
    copies(world, count=2)
    plan = world.plan()
    path = world.path("dir/copy1.jpg")
    set_read_only(path)
    try:
        report = world.apply(plan)
        assert [r.code for r in report.skipped] == ["file_read_only"]
        assert path.exists() and stored_files(world.root()) == []
    finally:
        set_read_only(path, False)


@pytest.mark.skipif(WINDOWS, reason="folder permissions are POSIX")
def test_read_only_folder_is_skipped(world: World) -> None:
    copies(world, count=2)
    plan = world.plan()
    folder = world.path("dir")
    os.chmod(folder, 0o555)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("running as a user who may write anywhere")
        report = world.apply(plan)
        assert [r.code for r in report.skipped] == ["file_read_only"]
        assert world.path("dir/copy1.jpg").exists()
    finally:
        os.chmod(folder, 0o755)


def test_read_only_root_marked_after_planning_is_skipped(world: World) -> None:
    copies(world, count=2)
    plan = world.plan()
    RootsRepo(world.db).set_read_only(world.root().id, True)
    report = world.apply(plan)
    assert [r.code for r in report.skipped] == ["root_read_only"]
    assert world.path("dir/copy1.jpg").exists() and stored_files(world.root()) == []


def test_read_only_disabled_root_after_planning_is_skipped(world: World) -> None:
    copies(world, count=2)
    plan = world.plan()
    RootsRepo(world.db).set_enabled(world.root().id, False)
    report = world.apply(plan)
    assert [r.code for r in report.skipped] == ["root_disabled"]
    assert world.path("dir/copy1.jpg").exists()


# --- failures -----------------------------------------------------------------------


def test_backend_failure_fails_the_item(world: World) -> None:
    copies(world, count=3)

    def refuse(request: RemovalRequest) -> None:
        if request.planned.src.name == "copy1.jpg":
            raise ActionError("the disk said no")

    world.backend.before_remove = refuse
    report = world.apply()
    assert [r.path.name for r in report.failed] == ["copy1.jpg"]
    assert [r.path.name for r in report.done] == ["copy2.jpg"]
    assert world.path("dir/copy1.jpg").exists()
    assert report.session_id is not None
    states = [op.state for op in world.operations(report.session_id)]
    assert states == [OpState.FAILED, OpState.DONE]


def test_misplaced_file_needs_attention_with_its_place(world: World) -> None:
    copies(world, count=2)

    def lose(request: RemovalRequest) -> None:
        raise fsops.MisplacedFile("could not move it back", request.planned.dst)

    world.backend.before_remove = lose
    report = world.apply()
    [result] = report.needs_attention
    assert result.stored is not None and result.stored.name == "copy1.jpg"
    assert report.session_id is not None
    [op] = world.operations(report.session_id)
    assert op.state is OpState.NEEDS_ATTENTION
    assert op.detail["path"] == str(result.stored)


# --- cancel -------------------------------------------------------------------------


def test_cancel_half_way_keeps_what_was_done_undoable(world: World) -> None:
    rels = copies(world, count=5)
    before = world.snapshot()
    job = JobContext()
    moved: list[str] = []

    def count(stored: object) -> None:
        moved.append("x")
        if len(moved) == 2:
            job.cancel.cancel()

    world.backend.after_remove = count
    report = world.apply(job=job)
    assert report.state is SessionState.CANCELLED
    assert len(report.done) == 2 and len(report.results) == 2
    untouched = [rel for rel in rels[1:] if world.path(rel).exists()]
    assert len(untouched) == 2
    assert report.session_id is not None
    assert len(world.operations(report.session_id)) == 2
    world.backend.after_remove = None
    undone = world.undo()
    assert len(undone.restored) == 2
    assert world.snapshot() == before
