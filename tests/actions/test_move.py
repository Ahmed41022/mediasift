"""Organizing: moves and verified copies that are logged first, never overwrite, and undo.

The four safety tests of phase 2 run on both paths (rename on one volume, verified copy to
another): dry run, undo, changed since the scan, read-only.
"""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.actions.move import COPY, MOVE, move_files
from mediasift.core.errors import LibraryError, SafetyError
from mediasift.core.types import FileStatus, MediaMetadata
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionKind, SessionState
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import CancelToken, JobContext
from tests.actions.conftest import make_symlink, set_read_only
from tests.actions.move_kit import MoveWorld, everything_below, temp_copies
from tests.actions.test_plan_world import MTIME, stored_files

WINDOWS = sys.platform == "win32"
BOTH = pytest.mark.parametrize("copy", [False, True], ids=["rename", "copy"])
RELS = ["camera/a.jpg", "camera/b.jpg", "phone/c.jpg"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MoveWorld]:
    made = MoveWorld(tmp_path)
    yield made
    made.close()


def library(world: MoveWorld, rels: list[str] = RELS) -> dict[str, int]:
    for number, rel in enumerate(rels):
        world.write(rel, f"picture {number}".encode())
    world.scan()
    return world.ids()


def sorted_rel(rel: str) -> str:
    return f"sorted/2020/{Path(rel).name}"


# --- dry run --------------------------------------------------------------------------


def test_planning_changes_nothing_on_disk_or_in_the_log(world: MoveWorld) -> None:
    library(world)
    world.write("sorted/2020/a.jpg", b"already there")  # listed, never touched
    before = everything_below(world.root().path)
    plan = world.organize_plan()
    again = world.organize_plan()
    assert plan == again
    assert everything_below(world.root().path) == before
    assert world.count_rows("op_sessions") == world.count_rows("operations") == 0
    assert {p.destination.name for p in plan.moves} == {"a (2).jpg", "b.jpg", "c.jpg"}


# --- moving -----------------------------------------------------------------------------


def test_rename_moves_logs_and_keeps_the_index_row(world: MoveWorld) -> None:
    ids = library(world)
    record = world.record("camera/a.jpg")
    MetadataRepo(world.db).put_many(
        [MetadataValue(record.id, "test", 1, MediaMetadata(width=7), 9, MTIME)]
    )
    report = world.organize()
    assert report.state is SessionState.DONE and len(report.done) == 3
    assert report.copied == []
    assert world.ids() == {sorted_rel(rel): ids[rel] for rel in RELS}
    for rel in RELS:
        assert not world.path(rel).exists()
        assert world.path(sorted_rel(rel)).stat().st_mtime_ns == MTIME
    # Metadata stays valid: same id, same size and time.
    meta = MetadataRepo(world.db).get(record.id)
    assert meta is not None and meta.width == 7
    assert report.session_id is not None
    session = OpLogRepo(world.db).get_session(report.session_id)
    assert session.kind is SessionKind.ORGANIZE
    ops = world.operations(report.session_id)
    assert [(op.action, op.backend, op.state) for op in ops] == [
        (OpAction.MOVE, MOVE, OpState.DONE)
    ] * 3
    assert all(op.signature is not None and op.dst is not None for op in ops)


@BOTH
def test_undo_is_the_identity(world: MoveWorld, copy: bool) -> None:
    ids = library(world, [*RELS, "صور العائلة/صورة ١.jpg", "My Holiday ✈ 2020 😀.jpg"])
    before = world.files()
    report = world.organize(copy=copy)
    assert len(report.done) == 5
    assert len(report.copied) == (5 if copy else 0)
    assert world.files() != before
    undone = world.undo()
    assert undone.state is SessionState.DONE
    assert undone.renamed == []
    assert world.files() == before
    assert world.ids() == ids
    assert temp_copies(world.folder) == []
    assert report.session_id is not None
    repo = OpLogRepo(world.db)
    assert repo.get_session(report.session_id).state is SessionState.UNDONE
    assert {op.state for op in repo.operations(report.session_id)} == {OpState.UNDONE}
    scan = world.scan()
    assert (scan.new, scan.missing, scan.moved, scan.changed) == (0, 0, 0, 0)
    assert world.ids() == ids


def test_copy_verifies_and_sends_the_original_to_the_quarantine(world: MoveWorld) -> None:
    ids = library(world)
    report = world.organize(copy=True)
    assert len(report.copied) == 3
    for rel in RELS:
        assert not world.path(rel).exists()
        assert world.path(sorted_rel(rel)).stat().st_mtime_ns == MTIME
    originals = stored_files(world.root())
    assert sorted(p.name for p in originals) == ["a.jpg", "b.jpg", "c.jpg"]
    assert world.ids() == {sorted_rel(rel): ids[rel] for rel in RELS}
    assert temp_copies(world.folder) == []
    assert report.session_id is not None
    ops = world.operations(report.session_id)
    assert [(op.action, op.state) for op in ops] == [
        (OpAction.COPY, OpState.DONE),
        (OpAction.REMOVE, OpState.DONE),
    ] * 3
    for copy_op, removal in zip(ops[::2], ops[1::2], strict=True):
        assert copy_op.backend == COPY and copy_op.full_hash == removal.full_hash
        assert removal.detail["copy_op"] == copy_op.id
        assert removal.keeper_path == copy_op.dst


def test_cross_volume_is_found_by_the_device(world: MoveWorld) -> None:
    source = world.write("a.jpg")
    assert fsops.on_same_volume(source, world.folder)
    assert not fsops.on_same_volume(source, world.folder / "nowhere")


def test_empty_plan_opens_no_session(world: MoveWorld) -> None:
    report = world.organize()
    assert report.session_id is None and world.count_rows("op_sessions") == 0


def test_organize_refuses_a_read_only_library(world: MoveWorld) -> None:
    library(world)
    plan = world.organize_plan()
    with (
        Database.open(world.folder / "library", write=False) as reader,
        pytest.raises(LibraryError),
    ):
        move_files(reader, world.items(plan))
    assert world.path("camera/a.jpg").exists()


# --- changed since the scan -----------------------------------------------------------


def _grown(path: Path) -> None:
    with open(path, "ab") as file:
        file.write(b"!")


def _touched(path: Path) -> None:
    os.utime(path, ns=(MTIME + 10**9, MTIME + 10**9))


def _replaced(path: Path) -> None:
    newcomer = path.with_name("newcomer.tmp")
    newcomer.write_bytes(path.read_bytes())
    os.utime(newcomer, ns=(MTIME, MTIME))
    os.unlink(path)
    os.rename(newcomer, path)


def _deleted(path: Path) -> None:
    os.unlink(path)


def _symlink(path: Path) -> None:
    outside = path.parents[2] / "outside.jpg"  # not in the library, so it never moves
    outside.write_bytes(b"outside")
    os.unlink(path)
    make_symlink(path, outside)


CHANGES: dict[str, tuple[Callable[[Path], None], str]] = {
    "size": (_grown, "changed"),
    "time": (_touched, "changed"),
    "replaced": (_replaced, "changed"),
    "deleted": (_deleted, "missing"),
    "symlink": (_symlink, "is_link"),
}


@BOTH
@pytest.mark.parametrize("change", sorted(CHANGES))
def test_changed_since_the_scan_is_skipped_and_the_rest_moves(
    world: MoveWorld, change: str, copy: bool
) -> None:
    ids = library(world)
    plan = world.organize_plan()
    make_change, code = CHANGES[change]
    path = world.path("camera/a.jpg")
    make_change(path)
    changed = path.read_bytes() if path.exists() else None
    report = world.organize(plan, copy=copy)
    assert report.state is SessionState.PARTIAL
    assert [(r.file_id, r.code) for r in report.skipped] == [(ids["camera/a.jpg"], code)]
    assert len(report.done) == 2
    assert (path.read_bytes() if path.exists() else None) == changed
    assert not world.path("sorted/2020/a.jpg").exists()
    assert report.session_id is not None
    skipped = [op for op in world.operations(report.session_id) if op.state is OpState.SKIPPED]
    assert [op.detail["code"] for op in skipped] == [code]
    assert world.path("sorted/2020/b.jpg").exists()


def test_content_changed_between_hash_and_copy_is_refused(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(world, ["a.jpg"])
    path = world.path("a.jpg")
    real = fsops.copy_verified

    def rewrite_then_copy(src: Path, *args: object) -> object:
        st = src.stat()
        src.write_bytes(b"PICTURE 0")  # same size, other bytes, same time
        os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))
        return real(src, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(fsops, "copy_verified", rewrite_then_copy)
    report = world.organize(copy=True)
    assert [r.code for r in report.skipped] == ["content_changed"]
    assert path.read_bytes() == b"PICTURE 0"
    assert temp_copies(world.folder) == [] and stored_files(world.root()) == []


# --- read-only ------------------------------------------------------------------------


@BOTH
def test_read_only_file_is_skipped(world: MoveWorld, copy: bool) -> None:
    library(world)
    plan = world.organize_plan()
    path = world.path("camera/a.jpg")
    set_read_only(path)
    try:
        report = world.organize(plan, copy=copy)
        assert [r.code for r in report.skipped] == ["file_read_only"]
        assert path.read_bytes() == b"picture 0" and len(report.done) == 2
    finally:
        set_read_only(path, False)


@BOTH
@pytest.mark.skipif(WINDOWS, reason="folder permissions are POSIX")
def test_read_only_target_folder_is_skipped(world: MoveWorld, copy: bool) -> None:
    if os.geteuid() == 0:  # type: ignore[attr-defined,unused-ignore]
        pytest.skip("root may write anywhere")
    library(world)
    folder = world.path("sorted/2020")
    folder.mkdir(parents=True)
    plan = world.organize_plan()
    os.chmod(folder, 0o555)
    try:
        report = world.organize(plan, copy=copy)
        assert {r.code for r in report.skipped} == {"target_read_only"}
        assert len(report.skipped) == 3 and report.done == []
        assert all(world.path(rel).exists() for rel in RELS)
        assert temp_copies(world.folder) == []
    finally:
        os.chmod(folder, 0o755)


def test_read_only_target_root_is_skipped(world: MoveWorld) -> None:
    library(world)
    plan = world.organize_plan()
    world.db.execute("UPDATE roots SET read_only = 1")
    report = world.organize(plan)
    assert {r.code for r in report.skipped} == {"root_read_only"}
    assert all(world.path(rel).exists() for rel in RELS)


def test_read_only_target_in_another_root_is_skipped(world: MoveWorld) -> None:
    library(world)
    world.root("archive")
    plan = world.organize_plan(target=world.path("sorted", "archive"))
    target_root = world.root("archive").id
    world.db.execute("UPDATE roots SET read_only = 1 WHERE id = ?", (target_root,))
    report = world.organize(plan)
    assert {r.code for r in report.skipped} == {"target_read_only"}
    assert all(world.path(rel).exists() for rel in RELS)


# --- collisions and places ------------------------------------------------------------


@BOTH
def test_a_file_that_appears_at_the_destination_is_never_overwritten(
    world: MoveWorld, copy: bool
) -> None:
    library(world)
    plan = world.organize_plan()
    world.write("sorted/2020/a.jpg", b"newcomer")
    report = world.organize(plan, copy=copy)
    assert [r.code for r in report.skipped] == ["target_exists"]
    assert world.path("sorted/2020/a.jpg").read_bytes() == b"newcomer"
    assert world.path("camera/a.jpg").read_bytes() == b"picture 0"
    assert temp_copies(world.folder) == []


def test_files_already_in_the_target_keep_their_names(world: MoveWorld) -> None:
    library(world)
    world.write("sorted/2020/a.jpg", b"older")
    world.write("sorted/2020/a (2).jpg", b"older too")
    world.write("phone/a.jpg", b"same name, other folder")
    world.scan()
    report = world.organize()
    assert world.path("sorted/2020/a.jpg").read_bytes() == b"older"
    assert world.path("sorted/2020/a (2).jpg").read_bytes() == b"older too"
    assert len(report.done) == 4
    assert world.path("sorted/2020/a (3).jpg").read_bytes() == b"picture 0"
    names = sorted(p.name for p in world.path("sorted/2020").iterdir())
    assert names == ["a (2).jpg", "a (3).jpg", "a (4).jpg", "a.jpg", "b.jpg", "c.jpg"]


def test_a_file_already_in_place_is_left_alone(world: MoveWorld) -> None:
    ids = library(world, ["sorted/2020/a.jpg", "b.jpg"])
    plan = world.organize_plan()
    [in_place] = plan.in_place
    assert in_place.file.id == ids["sorted/2020/a.jpg"]
    assert in_place.destination == in_place.file.path
    report = world.organize(plan)
    assert [r.file_id for r in report.done] == [ids["b.jpg"]]
    assert report.session_id is not None
    assert len(world.operations(report.session_id)) == 1


def test_a_case_only_change_is_in_place_where_case_does_not_count(world: MoveWorld) -> None:
    library(world, ["sorted/2020/A.JPG"])
    case_sensitive = world.root().case_sensitive
    plan = world.organize_plan("{year}/{name}{ext}")
    [planned] = plan.files
    assert planned.in_place is (not case_sensitive)
    if case_sensitive:
        assert planned.destination.name == "A.jpg"
    else:
        assert planned.note and planned.destination == planned.file.path


@BOTH
def test_destination_in_another_root_on_the_same_disk(world: MoveWorld, copy: bool) -> None:
    ids = library(world)
    world.root("archive")
    before = world.files()
    plan = world.organize_plan(target=world.path("sorted", "archive"))
    report = world.organize(plan, copy=copy)
    assert len(report.done) == 3
    archive = world.root("archive").id
    records = FilesRepo(world.db).get_many(ids.values())
    assert {record.root_id for record in records.values()} == {archive}
    world.undo()
    assert world.files() == before
    assert world.ids() == ids


# --- copies that fail -----------------------------------------------------------------


def test_a_copy_that_reads_back_wrong_leaves_the_source(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(world, ["a.jpg", "b.jpg"])
    real = fsops._set_times

    def corrupt(temp: Path, source: os.stat_result) -> None:
        with open(temp, "r+b") as file:
            file.write(b"X")
        real(temp, source)

    monkeypatch.setattr(fsops, "_set_times", corrupt)
    report = world.organize(copy=True)
    assert [r.code for r in report.skipped] == ["copy_mismatch"] * 2
    assert world.path("a.jpg").read_bytes() == b"picture 0"
    assert not world.path("sorted/2020/a.jpg").exists()
    assert temp_copies(world.folder) == [] and stored_files(world.root()) == []
    assert report.session_id is not None
    ops = world.operations(report.session_id)
    assert [(op.action, op.state) for op in ops] == [(OpAction.COPY, OpState.SKIPPED)] * 2


def test_a_full_disk_leaves_the_source_and_no_copy(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(world, ["a.jpg"])
    before = world.files()

    def full(handle: int, data: bytes) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(fsops, "write_all", full)
    report = world.organize(copy=True)
    assert [r.state for r in report.results] == [OpState.FAILED]
    assert world.files() == before
    assert temp_copies(world.folder) == []
    assert world.ids() == {"a.jpg": world.record("a.jpg").id}


def test_original_that_cannot_go_to_the_quarantine_leaves_both(world: MoveWorld) -> None:
    ids = library(world, ["a.jpg"])

    def refuse(request: object) -> None:
        raise SafetyError("the quarantine is full", code="unsupported")

    world.backend.before_remove = refuse
    report = world.organize(copy=True)
    [result] = report.results
    assert result.state is OpState.FAILED and result.copied and "both" in result.message
    assert world.path("a.jpg").exists() and world.path("sorted/2020/a.jpg").exists()
    assert world.ids() == {"a.jpg": ids["a.jpg"]}  # the row stays with the original
    world.backend.before_remove = None
    undone = world.undo()
    assert [r.state for r in undone.results] == [OpState.DONE]
    assert set(world.files()) == {"a.jpg"}
    assert [p.name for p in stored_files(world.root())] == ["a.jpg"]  # the copy


# --- cancel ---------------------------------------------------------------------------


@BOTH
def test_cancel_stops_between_files_and_can_be_undone(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch, copy: bool
) -> None:
    ids = library(world)
    before = world.files()
    token = CancelToken()
    real = fsops.move_no_replace

    def move_then_cancel(*args: object) -> object:
        moved = real(*args)  # type: ignore[arg-type]
        token.cancel()
        return moved

    monkeypatch.setattr(fsops, "move_no_replace", move_then_cancel)
    report = world.organize(job=JobContext(token), copy=copy)
    monkeypatch.undo()
    assert report.state is SessionState.CANCELLED
    assert len(report.done) == 1
    assert world.path("camera/b.jpg").exists() and world.path("phone/c.jpg").exists()
    assert world.recover().settled == ()
    world.undo()
    assert world.files() == before and world.ids() == ids


def test_cancel_inside_a_copy_removes_the_temporary_copy(
    world: MoveWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(world, ["a.jpg", "b.jpg"])
    before = world.files()
    token = CancelToken()
    real = fsops._create_new

    def create_then_cancel(temp: Path) -> object:
        made = real(temp)
        token.cancel()
        return made

    monkeypatch.setattr(fsops, "_create_new", create_then_cancel)
    report = world.organize(job=JobContext(token), copy=True)
    assert report.state is SessionState.CANCELLED and report.results == ()
    assert world.files() == before and temp_copies(world.folder) == []
    assert report.session_id is not None
    [op] = world.operations(report.session_id)
    assert (op.action, op.state) == (OpAction.COPY, OpState.FAILED)
    assert world.recover().settled == ()


# --- names ----------------------------------------------------------------------------


@BOTH
def test_arabic_and_emoji_names_and_target(world: MoveWorld, copy: bool) -> None:
    rels = ["رحلة/شاطئ.jpg", "😀/My Holiday ✈ 2020 😀.jpg", "Ünïcödé/é.jpg"]
    ids = library(world, rels)
    before = world.files()
    target = world.path("مرتب ✈")
    plan = world.organize_plan("{year}/{name}{ext}", target=target)
    report = world.organize(plan, copy=copy)
    assert len(report.done) == 3
    for rel in rels:
        assert (target / "2020" / Path(rel).name).exists()
    world.undo()
    assert world.files() == before and world.ids() == ids


def test_roots_are_reloaded_so_a_disabled_target_root_is_refused(world: MoveWorld) -> None:
    library(world)
    plan = world.organize_plan()
    RootsRepo(world.db).set_enabled(world.root().id, False)
    report = world.organize(plan)
    assert {r.code for r in report.skipped} == {"root_disabled"}
    assert FilesRepo(world.db).get(report.skipped[0].file_id).status is FileStatus.PRESENT
