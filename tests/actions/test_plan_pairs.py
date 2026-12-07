"""Live Photos stay whole through planning, applying and undo.

Folders A and B of one root each hold a Live Photo (still and movie); B's are byte copies of
A's unless a test says otherwise, so the exact matcher finds one group of stills and one of
movies. The movies are fake bytes: nothing here reads them as video.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.actions.plan import ActionPlan
from mediasift.core.types import (
    Choice,
    FileStatus,
    MatchGroup,
    MatchKind,
    MatchMember,
)
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo
from mediasift.db.oplog import SessionState
from tests.actions.conftest import set_read_only
from tests.actions.test_plan_world import World, stored_files
from tests.media.phone import fake_live_photo, fake_movie, still_bytes

A_STILL, A_MOTION = "A/IMG_0001.JPG", "A/IMG_0001.MOV"
B_STILL, B_MOTION = "B/IMG_0001.JPG", "B/IMG_0001.MOV"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


@pytest.fixture
def pairs(world: World) -> World:
    """A full Live Photo in A, and a byte copy of it in B."""
    fake_live_photo(world.root().path / "A", "IMG_0001").copy_to(world.root().path / "B")
    world.index()
    return world


def codes(plan: ActionPlan) -> list[str]:
    return sorted(w.code for w in plan.warnings)


def planned(plan: ActionPlan) -> list[str]:
    return [item.file.rel_path.as_posix() for item in plan.items]


def size(world: World, rel: str) -> int:
    return world.path(rel).stat().st_size


# --- planning -----------------------------------------------------------------------


def test_removing_a_still_removes_its_motion_part_too(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    plan = pairs.plan()
    assert planned(plan) == [B_STILL, B_MOTION]
    assert plan.warnings == ()
    still, motion = plan.items
    assert motion.goes_with == still.file.id and still.goes_with is None
    assert motion.reason == "motion part of the Live Photo " + str(pairs.path(B_STILL)) + (
        ": it goes with the photo"
    )
    assert motion.group_id == still.group_id
    assert [k.record.rel_path.as_posix() for k in motion.keepers] == [A_MOTION]
    assert plan.bytes_freed == size(pairs, B_STILL) + size(pairs, B_MOTION)
    assert plan.groups == 1


def test_removing_a_motion_part_alone_is_refused(pairs: World) -> None:
    pairs.keep_first(A_MOTION, B_MOTION)
    plan = pairs.plan()
    assert plan.items == ()
    assert codes(plan) == ["pair_part"]
    assert plan.warnings[0].message == (
        f"{pairs.path(B_MOTION)} is part of the Live Photo {pairs.path(B_STILL)}; remove the "
        "photo to remove both"
    )


def test_a_motion_part_kept_elsewhere_keeps_its_photo(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    pairs.decide({B_MOTION: Choice.KEEP})
    plan = pairs.plan()
    assert plan.items == ()
    assert codes(plan) == ["pair_kept"]
    assert plan.warnings[0].file_id == pairs.record(B_STILL).id


def test_crossed_decisions_remove_nothing(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    pairs.keep_first(B_MOTION, A_MOTION)
    plan = pairs.plan()
    assert plan.items == ()
    assert codes(plan) == ["pair_kept", "pair_part"]


def test_duplicated_pairs_are_planned_once(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    pairs.keep_first(A_MOTION, B_MOTION)
    plan = pairs.plan()
    assert planned(plan) == [B_STILL, B_MOTION]
    assert plan.warnings == ()
    still, motion = plan.items
    assert motion.goes_with == still.file.id and motion.reason == ""
    assert motion.group_id != still.group_id
    assert plan.bytes_freed == size(pairs, B_STILL) + size(pairs, B_MOTION)


def test_a_motion_part_changed_since_the_scan_keeps_both(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    pairs.write(B_MOTION, fake_movie(5), mtime_ns=1_700_000_000 * 10**9)
    plan = pairs.plan()
    assert plan.items == ()
    assert codes(plan) == ["changed", "pair_incomplete"]


def test_a_motion_part_that_is_no_copy_of_the_kept_one_keeps_both(pairs: World) -> None:
    pairs.write(B_MOTION, fake_movie(5), mtime_ns=1_700_000_000 * 10**9)
    pairs.index()
    pairs.keep_first(A_STILL, B_STILL)
    plan = pairs.plan()
    assert plan.items == ()
    assert codes(plan) == ["keeper_unverifiable", "pair_incomplete"]


def test_a_still_that_fails_its_check_keeps_its_motion_part(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    pairs.keep_first(A_MOTION, B_MOTION)
    pairs.write(B_STILL, still_bytes(5), mtime_ns=1_700_000_000 * 10**9)
    plan = pairs.plan()
    assert plan.items == ()
    assert codes(plan) == ["changed", "pair_part"]


def test_a_read_only_motion_part_keeps_both(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    set_read_only(pairs.path(B_MOTION))
    try:
        plan = pairs.plan()
    finally:
        set_read_only(pairs.path(B_MOTION), False)
    assert plan.items == ()
    assert codes(plan) == ["file_read_only", "pair_incomplete"]


def test_a_photo_whose_copy_has_no_movie(world: World) -> None:
    full = fake_live_photo(world.root().path / "A", "IMG_0001")
    (world.root().path / "B").mkdir()
    (world.root().path / B_STILL).write_bytes(full.first.read_bytes())
    world.index()

    world.keep_first(A_STILL, B_STILL)
    assert planned(world.plan()) == [B_STILL]

    world.keep_first(B_STILL, A_STILL)
    plan = world.plan()
    assert plan.items == ()
    assert codes(plan) == ["keeper_unverifiable", "pair_incomplete"]


def test_a_still_saved_twice_takes_the_movie_with_the_last_one(world: World) -> None:
    folder = world.root().path / "A"
    fake_live_photo(folder, "IMG_0001", still_ext=".HEIC")
    (folder / "IMG_0001.JPG").write_bytes(still_bytes(3))
    for name in ("IMG_0001.HEIC", "IMG_0001.JPG", "IMG_0001.MOV"):
        target = world.root().path / "B" / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((folder / name).read_bytes())
    world.index()

    world.keep_first("A/IMG_0001.JPG", "B/IMG_0001.JPG")
    assert planned(world.plan()) == ["B/IMG_0001.JPG"]

    world.keep_first("A/IMG_0001.HEIC", "B/IMG_0001.HEIC")
    plan = world.plan()
    assert planned(plan) == ["B/IMG_0001.HEIC", "B/IMG_0001.JPG", "B/IMG_0001.MOV"]
    assert plan.items[2].goes_with == world.record("B/IMG_0001.JPG").id


def test_the_motion_part_follows_its_still_whatever_the_spelling(world: World) -> None:
    for folder in ("A", "B"):
        (world.root().path / folder).mkdir()
        world.write(f"{folder}/img_0001.jpg", still_bytes(1))
        world.write(f"{folder}/IMG_0001.MOV", fake_movie(1))
    world.index()
    world.keep_first("A/img_0001.jpg", "B/img_0001.jpg")
    assert planned(world.plan()) == ["B/img_0001.jpg", "B/IMG_0001.MOV"]


def test_a_plan_of_chosen_groups_still_takes_the_motion_part(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    groups = MatchesRepo(pairs.db).groups_of_file(pairs.record(B_STILL).id)
    assert planned(pairs.plan(group_ids=groups)) == [B_STILL, B_MOTION]


def test_similar_photos_take_their_motion_parts_along(world: World) -> None:
    fake_live_photo(world.root().path / "A", "IMG_0001", seed=1)
    fake_live_photo(world.root().path / "B", "IMG_0001", seed=2)
    world.scan()
    files = FilesRepo(world.db)
    stills = [world.record(A_STILL), world.record(B_STILL)]
    group = MatchGroup(MatchKind.SIMILAR_IMAGE, tuple(MatchMember(r.id) for r in stills))
    MatchesRepo(world.db).replace_run(
        MatchKind.SIMILAR_IMAGE, [group], matcher="test", matcher_version=1
    )
    world.keep_first(A_STILL, B_STILL)
    before = world.snapshot()

    plan = world.plan(kind=MatchKind.SIMILAR_IMAGE)
    assert planned(plan) == [B_STILL, B_MOTION]
    keepers = [k.record.rel_path.as_posix() for k in plan.items[1].keepers]
    assert sorted(keepers) == [A_STILL, A_MOTION]

    report = world.apply(plan)
    assert report.state is SessionState.DONE and len(report.done) == 2
    assert world.undo(report.session_id).state is SessionState.DONE
    assert world.snapshot() == before
    assert {files.get(r.id).status for r in stills} == {FileStatus.PRESENT}


# --- applying and undo --------------------------------------------------------------


def test_dry_run_changes_nothing(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    before = pairs.snapshot()
    assert len(pairs.plan().items) == 2
    assert pairs.snapshot() == before
    assert stored_files(pairs.root()) == []
    assert pairs.count_rows("op_sessions") == 0


def test_apply_then_undo_is_the_identity(pairs: World) -> None:
    pairs.keep_first(A_STILL, B_STILL)
    before = pairs.snapshot()
    report = pairs.apply()

    assert report.state is SessionState.DONE
    assert sorted(r.path.name for r in report.done) == ["IMG_0001.JPG", "IMG_0001.MOV"]
    assert not pairs.path(B_STILL).exists() and not pairs.path(B_MOTION).exists()
    assert len(stored_files(pairs.root())) == 2
    assert {op.session_id for op in pairs.operations(report.session_id or 0)} == {report.session_id}
    assert report.bytes_freed == size(pairs, A_STILL) + size(pairs, A_MOTION)

    undone = pairs.undo(report.session_id)
    assert undone.state is SessionState.DONE
    assert pairs.snapshot() == before
    assert stored_files(pairs.root()) == []
    for rel in (B_STILL, B_MOTION):
        assert pairs.record(rel).status is FileStatus.PRESENT
