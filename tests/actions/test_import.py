"""Import: verified copies from a card that is never changed, logged first, undone to quarantine.

The four safety tests of phase 2 (dry run, undo, a file changed meanwhile, read-only), plus
known content, resume, a full disk and a card unplugged in the middle.
"""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.actions.importing import DISK_FULL, IMPORT, import_files
from mediasift.core.errors import LibraryError
from mediasift.core.types import FileStatus
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionKind, SessionState
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.organize.importing import IN_LIBRARY
from tests.actions.conftest import digest
from tests.actions.import_kit import ImportWorld, items_of
from tests.actions.move_kit import temp_copies
from tests.actions.test_plan_world import stored_files

WINDOWS = sys.platform == "win32"
RELS = ["DCIM/a.jpg", "DCIM/b.jpg", "Videos/c.mp4"]  # planned in this order: by path


@pytest.fixture
def world(tmp_path: Path) -> Iterator[ImportWorld]:
    made = ImportWorld(tmp_path)
    yield made
    made.close()


def card(world: ImportWorld, rels: list[str] = RELS) -> None:
    for number, rel in enumerate(rels):
        world.put(rel, f"picture {number}".encode())


def imported(world: ImportWorld) -> list[str]:
    return sorted(world.target_files())


def after_calls(count: int, action: Callable[[], None], real: Callable[..., object]) -> object:
    """``real``, running ``action`` right after its ``count``-th call."""
    calls: list[int] = []

    def hooked(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        calls.append(1)
        if len(calls) == count:
            action()
        return result

    return hooked


# --- importing ------------------------------------------------------------------------


def test_import_copies_logs_and_indexes_with_the_hash(world: ImportWorld) -> None:
    card(world)
    before = world.card_snapshot()
    report = world.run_import()
    assert report.state is SessionState.DONE and len(report.done) == 3
    assert imported(world) == ["2020/a.jpg", "2020/b.jpg", "2020/c.mp4"]
    assert world.card_snapshot() == before  # the source is only read
    assert world.target_files()["2020/a.jpg"][1] == world.card("DCIM/a.jpg").stat().st_mtime_ns
    assert report.session_id is not None
    session = OpLogRepo(world.db).get_session(report.session_id)
    assert session.kind is SessionKind.IMPORT
    ops = world.operations(report.session_id)
    assert [(op.action, op.backend, op.state) for op in ops] == [
        (OpAction.IMPORT, IMPORT, OpState.DONE)
    ] * 3
    assert temp_copies(world.folder) == []
    for result in report.done:
        assert result.file_id is not None
        record = FilesRepo(world.db).get(result.file_id)
        assert record.path == result.destination and record.status is FileStatus.PRESENT
        stored = FeaturesRepo(world.db).get(result.file_id, FEATURE_FULL, FULL_VERSION)
        assert stored == digest(result.source.read_bytes())


def test_import_then_undo_leaves_the_target_as_before(world: ImportWorld) -> None:
    card(world)
    world.write("sorted/2020/a.jpg", b"was there before")
    world.scan()
    card_before, library_before, ids = world.card_snapshot(), world.files(), world.ids()
    report = world.run_import()
    assert len(report.done) == 3 and world.files() != library_before
    undone = world.undo()
    assert [r.state for r in undone.results] == [OpState.DONE] * 3
    assert world.files() == library_before and world.ids() == ids
    assert world.card_snapshot() == card_before
    # Undone copies wait in the quarantine; their rows are missing, as for any removed file.
    assert sorted(p.name for p in stored_files(world.root())) == ["a (2).jpg", "b.jpg", "c.mp4"]
    for result in report.done:
        assert result.file_id is not None
        assert FilesRepo(world.db).get(result.file_id).status is FileStatus.MISSING
    assert report.session_id is not None
    assert OpLogRepo(world.db).get_session(report.session_id).state is SessionState.UNDONE


def test_undo_goes_newest_first_and_never_needs_the_card(world: ImportWorld) -> None:
    card(world)
    report = world.run_import()
    os.rename(world.card(), world.folder / "unplugged")
    undone = world.undo()
    assert [r.original.name for r in undone.results] == ["c.mp4", "b.jpg", "a.jpg"]
    assert imported(world) == [] and report.session_id is not None


def test_a_changed_copy_needs_attention_and_stays(world: ImportWorld) -> None:
    card(world, ["a.jpg", "b.jpg"])
    world.run_import()
    world.path("sorted/2020/a.jpg").write_bytes(b"edited after the import")
    undone = world.undo()
    assert sorted(r.state for r in undone.results) == [OpState.DONE, OpState.NEEDS_ATTENTION]
    assert world.path("sorted/2020/a.jpg").read_bytes() == b"edited after the import"
    assert imported(world) == ["2020/a.jpg"]


def test_import_refuses_a_read_only_library(world: ImportWorld) -> None:
    card(world)
    plan = world.import_plan()
    reader = Database.open(world.folder / "library", write=False)
    try:
        with pytest.raises(LibraryError):
            import_files(reader, items_of(plan))
    finally:
        reader.close()


def test_empty_plan_opens_no_session(world: ImportWorld) -> None:
    world.card().mkdir()
    report = world.run_import()
    assert report.session_id is None and world.count_rows("op_sessions") == 0


# --- known content and resume ---------------------------------------------------------


def test_a_second_import_copies_nothing(world: ImportWorld) -> None:
    card(world)
    world.run_import()
    again = world.import_plan()
    assert again.files == ()
    assert {k.code for k in again.known} == {IN_LIBRARY}
    assert sorted(k.match.name for k in again.known) == ["a.jpg", "b.jpg", "c.mp4"]
    assert world.run_import(again).session_id is None


def test_new_files_on_the_card_are_imported_next_time(world: ImportWorld) -> None:
    card(world, ["a.jpg"])
    world.run_import()
    world.put("b.jpg", b"taken later")
    report = world.run_import()
    assert [r.source.name for r in report.done] == ["b.jpg"]
    assert imported(world) == ["2020/a.jpg", "2020/b.jpg"]


def test_cancel_stops_between_files_and_resume_copies_the_rest(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world)
    before = world.card_snapshot()
    token = CancelToken()
    monkeypatch.setattr(
        fsops, "move_no_replace", after_calls(1, token.cancel, fsops.move_no_replace)
    )
    report = world.run_import(job=JobContext(token))
    monkeypatch.undo()
    assert report.state is SessionState.CANCELLED and len(report.done) == 1
    assert report.not_reached == 2
    assert world.recover().settled == ()
    resumed = world.run_import()
    assert len(resumed.done) == 2
    assert imported(world) == ["2020/a.jpg", "2020/b.jpg", "2020/c.mp4"]
    assert world.card_snapshot() == before


def test_cancel_inside_a_copy_leaves_nothing(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world, ["a.jpg"])
    token = CancelToken()
    real = fsops._create_new

    def create_then_cancel(temp: Path) -> object:
        made = real(temp)
        token.cancel()
        return made

    monkeypatch.setattr(fsops, "_create_new", create_then_cancel)
    report = world.run_import(job=JobContext(token))
    assert report.state is SessionState.CANCELLED and report.results == ()
    assert imported(world) == [] and temp_copies(world.folder) == []
    assert report.session_id is not None
    [op] = world.operations(report.session_id)
    assert (op.action, op.state) == (OpAction.IMPORT, OpState.FAILED)


# --- changes and failures -------------------------------------------------------------


def test_a_file_changed_while_it_is_copied_is_not_copied_half(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world, ["a.jpg", "b.jpg"])
    real = fsops.write_all
    source = world.card("a.jpg")

    def write_and_change(handle: int, data: bytes) -> None:
        real(handle, data)
        if data == b"picture 0":
            with open(source, "ab") as file:
                file.write(b" and more")

    monkeypatch.setattr(fsops, "write_all", write_and_change)
    report = world.run_import()
    [skipped] = report.skipped
    assert (skipped.source, skipped.code) == (source, "changed")
    assert imported(world) == ["2020/b.jpg"]
    assert temp_copies(world.folder) == []
    assert report.state is SessionState.PARTIAL


def test_a_file_changed_after_planning_is_skipped(world: ImportWorld) -> None:
    world.put("a.jpg", b"first")
    world.put("b.jpg", b"the second")
    plan = world.import_plan()
    assert [p.file.full_hash for p in plan.files] == [None, None]  # sizes differ: not hashed
    world.put("a.jpg", b"first, edited")
    report = world.run_import(plan)
    assert [r.code for r in report.skipped] == ["changed"]
    assert imported(world) == ["2020/b.jpg"]


def test_content_changed_without_a_trace_after_planning_is_skipped(world: ImportWorld) -> None:
    card(world, ["a.jpg", "b.jpg"])  # the same size, so the plan hashed them
    plan = world.import_plan()
    st = world.card("a.jpg").stat()
    with open(world.card("a.jpg"), "r+b") as file:  # same file, size and time
        file.write(b"PICTURE 0")
    os.utime(world.card("a.jpg"), ns=(st.st_atime_ns, st.st_mtime_ns))
    report = world.run_import(plan)
    assert [r.code for r in report.skipped] == ["changed"]
    assert imported(world) == ["2020/b.jpg"]


def test_a_file_that_appears_at_the_destination_is_never_overwritten(world: ImportWorld) -> None:
    card(world, ["a.jpg"])
    plan = world.import_plan()
    world.write("sorted/2020/a.jpg", b"arrived meanwhile")
    report = world.run_import(plan)
    assert [r.code for r in report.skipped] == ["target_exists"]
    assert world.path("sorted/2020/a.jpg").read_bytes() == b"arrived meanwhile"


@pytest.mark.skipif(WINDOWS, reason="folder permissions are POSIX")
def test_a_read_only_target_folder_is_skipped(world: ImportWorld) -> None:
    if os.geteuid() == 0:  # type: ignore[attr-defined,unused-ignore]
        pytest.skip("root may write anywhere")
    card(world)
    folder = world.path("sorted/2020")
    folder.mkdir(parents=True)
    plan = world.import_plan()
    os.chmod(folder, 0o555)
    try:
        report = world.run_import(plan)
        assert {r.code for r in report.skipped} == {"target_read_only"}
        assert len(report.skipped) == 3 and report.done == []
        assert temp_copies(world.folder) == []
    finally:
        os.chmod(folder, 0o755)
    assert imported(world) == []


def test_a_target_root_made_read_only_after_planning_is_skipped(world: ImportWorld) -> None:
    card(world)
    plan = world.import_plan()
    world.db.execute("UPDATE roots SET read_only = 1")
    report = world.run_import(plan)
    assert {r.code for r in report.skipped} == {"target_read_only"}
    assert imported(world) == [] and report.state is SessionState.FAILED


def test_a_full_disk_stops_the_import_and_leaves_nothing(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world)
    before = world.card_snapshot()
    real = fsops.write_all
    calls: list[int] = []

    def full_on_the_second(handle: int, data: bytes) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        real(handle, data)

    monkeypatch.setattr(fsops, "write_all", full_on_the_second)
    report = world.run_import()
    monkeypatch.undo()
    assert report.state is SessionState.PARTIAL and report.stopped is not None
    assert [(r.state, r.code) for r in report.results] == [
        (OpState.DONE, None),
        (OpState.FAILED, DISK_FULL),
    ]
    assert report.not_reached == 1
    assert imported(world) == ["2020/a.jpg"] and temp_copies(world.folder) == []
    assert world.card_snapshot() == before
    resumed = world.run_import()  # room again
    assert len(resumed.done) == 2 and len(imported(world)) == 3


def test_a_full_disk_at_once_fails_the_session(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world)

    def full(handle: int, data: bytes) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(fsops, "write_all", full)
    report = world.run_import()
    assert report.state is SessionState.FAILED
    assert len(report.results) == 1 and report.not_reached == 2
    assert imported(world) == [] and temp_copies(world.folder) == []


def test_an_unplugged_card_stops_the_import(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world)
    before = world.card_snapshot()
    away = world.folder / "unplugged"

    def unplug() -> None:
        os.rename(world.card(), away)

    monkeypatch.setattr(fsops, "move_no_replace", after_calls(1, unplug, fsops.move_no_replace))
    report = world.run_import()
    monkeypatch.undo()
    assert report.state is SessionState.PARTIAL and report.stopped is not None
    assert len(report.done) == 1 and report.not_reached == 2
    assert imported(world) == ["2020/a.jpg"] and temp_copies(world.folder) == []
    os.rename(away, world.card())  # plugged in again
    assert world.card_snapshot() == before
    resumed = world.run_import()
    assert len(resumed.done) == 2 and len(imported(world)) == 3


def test_a_file_that_vanishes_mid_copy_leaves_nothing(
    world: ImportWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(world, ["a.jpg", "b.jpg"])
    real = fsops._set_times
    source = world.card("a.jpg")

    # Right after the bytes were read (Windows cannot rename a file that is open).
    def remove_then_set_times(temp: Path, st: os.stat_result) -> None:
        if source.exists():
            os.rename(source, world.folder / "taken away.jpg")
        real(temp, st)

    monkeypatch.setattr(fsops, "_set_times", remove_then_set_times)
    report = world.run_import()
    assert [r.state for r in report.results] == [OpState.SKIPPED, OpState.DONE]
    assert imported(world) == ["2020/b.jpg"] and temp_copies(world.folder) == []


# --- names ----------------------------------------------------------------------------


def test_arabic_and_emoji_names_import_and_undo(world: ImportWorld) -> None:
    rels = ["رحلة/شاطئ.jpg", "😀/My Holiday ✈ 2020 😀.jpg", "Ünïcödé/é.jpg"]
    card(world, rels)
    before, library = world.card_snapshot(), world.files()
    target = world.path("مرتب ✈")
    report = world.run_import(world.import_plan(target=target))
    assert len(report.done) == 3
    for rel in rels:
        assert (target / "2020" / Path(rel).name).exists()
    world.undo()
    assert world.files() == library and world.card_snapshot() == before
