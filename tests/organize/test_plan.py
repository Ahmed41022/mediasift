"""The organize plan: what it refuses, what it reports, and that it never changes anything."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from mediasift.core.errors import ConfigError, SafetyError
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.core.types import MediaMetadata, MediaType
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.organize.dates import DateSource
from mediasift.organize.plan import CASE_ONLY
from mediasift.organize.templates import ChangeKind
from tests.actions.move_kit import MoveWorld, everything_below
from tests.actions.test_plan_world import MTIME


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MoveWorld]:
    made = MoveWorld(tmp_path)
    yield made
    made.close()


def scanned(world: MoveWorld, *rels: str) -> None:
    for number, rel in enumerate(rels):
        world.write(rel, f"picture {number}".encode())
    world.scan()


def destinations(world: MoveWorld, **options: object) -> dict[str, str]:
    plan = world.organize_plan(**options)  # type: ignore[arg-type]
    return {
        p.file.rel_path.as_posix(): p.destination.relative_to(world.target()).as_posix()
        for p in plan.moves
    }


# --- the target -----------------------------------------------------------------------


def test_target_outside_the_library_is_refused(world: MoveWorld) -> None:
    scanned(world, "a.jpg")
    with pytest.raises(SafetyError) as caught:
        world.organize_plan(target=world.folder / "elsewhere")
    assert caught.value.code == "target_outside_root"
    assert "as a folder first" in str(caught.value)


def test_target_in_a_read_only_root_is_refused(world: MoveWorld) -> None:
    scanned(world, "a.jpg")
    (world.folder / "archive").mkdir()
    RootsRepo(world.db).add(world.folder / "archive", read_only=True)
    with pytest.raises(SafetyError) as caught:
        world.organize_plan(target=world.folder / "archive" / "sorted")
    assert caught.value.code == "target_read_only"


def test_target_in_a_disabled_root_is_refused(world: MoveWorld) -> None:
    scanned(world, "a.jpg")
    RootsRepo(world.db).set_enabled(world.root().id, False)
    with pytest.raises(SafetyError) as caught:
        world.organize_plan()
    assert caught.value.code == "root_disabled"


@pytest.mark.parametrize(
    ("make", "code"),
    [("quarantine", "in_quarantine"), ("file", "not_regular")],
)
def test_target_that_is_no_folder_to_use_is_refused(world: MoveWorld, make: str, code: str) -> None:
    scanned(world, "a.jpg")
    quarantine = make == "quarantine"
    target = world.path(f"{QUARANTINE_FOLDER}/x") if quarantine else world.write("sorted")
    with pytest.raises(SafetyError) as caught:
        world.organize_plan(target=target)
    assert caught.value.code == code


def test_a_bad_template_fails_before_any_file(world: MoveWorld) -> None:
    scanned(world, "a.jpg")
    with pytest.raises(ConfigError):
        world.organize_plan("{year}/{nope}{ext}")


# --- what the plan says ---------------------------------------------------------------


def test_each_file_gets_a_date_its_source_and_a_place(world: MoveWorld) -> None:
    scanned(world, "IMG_20190305_101010.jpg", "plain.jpg")
    plan = world.organize_plan("{year}/{month:02}/{name}{ext}")
    by_name = {p.file.rel_path.name: p for p in plan.files}
    named = by_name["IMG_20190305_101010.jpg"]
    assert named.date.source is DateSource.FILENAME
    assert named.date.local == datetime(2019, 3, 5, 10, 10, 10)
    assert named.destination == world.target() / "2019" / "03" / "IMG_20190305_101010.jpg"
    plain = by_name["plain.jpg"]
    assert plain.date.source is DateSource.MODIFIED
    assert plain.destination.parent.parent.name == str(plain.date.local.year)
    assert plan.template == "{year}/{month:02}/{name}{ext}"


def test_exif_date_and_a_conflict_with_the_name_are_reported(world: MoveWorld) -> None:
    scanned(world, "IMG_20190305_101010.jpg")
    record = world.record("IMG_20190305_101010.jpg")
    meta = MediaMetadata(
        taken_at=datetime(2021, 7, 1, 9, 0), taken_source="exif", camera_make="Canon"
    )
    MetadataRepo(world.db).put_many(
        [MetadataValue(record.id, "test", 1, meta, record.signature.size, MTIME)]
    )
    [planned] = world.organize_plan("{year}/{make}/{name}{ext}").files
    assert planned.date.source is DateSource.EXIF
    assert planned.date.conflict is not None
    assert planned.destination == world.target() / "2021" / "Canon" / "IMG_20190305_101010.jpg"


def test_name_changes_are_listed(world: MoveWorld) -> None:
    scanned(world, "a.jpg", "b.JPG")
    plan = world.organize_plan("{camera}/{name}{ext}")
    for planned in plan.files:
        assert planned.destination.parent.name == "Unknown"
        assert ChangeKind.EMPTY in {change.kind for change in planned.changes}
    assert {p.destination.name for p in plan.files} == {"a.jpg", "b.jpg"}


def test_collisions_are_numbered_and_files_in_the_target_stay_taken(world: MoveWorld) -> None:
    scanned(world, "x/a.jpg", "y/a.jpg", "z/A.jpg")
    world.write("sorted/2020/a.jpg", b"not indexed, still taken")
    found = destinations(world)
    assert sorted(v.lower() for v in found.values()) == [
        "2020/a (2).jpg",
        "2020/a (3).jpg",
        "2020/a (4).jpg",
    ]
    assert found["x/a.jpg"] == "2020/a (2).jpg"  # in path order
    numbered = world.organize_plan().moves[1]
    assert ChangeKind.NUMBERED in {change.kind for change in numbered.changes}


def test_in_place_and_case_only(world: MoveWorld) -> None:
    scanned(world, "sorted/2020/a.jpg", "sorted/2020/B.JPG")
    plan = world.organize_plan()
    by_name = {p.file.rel_path.name: p for p in plan.files}
    assert by_name["a.jpg"].in_place and by_name["a.jpg"].note == ""
    upper = by_name["B.JPG"]
    if world.root().case_sensitive:
        assert not upper.in_place and upper.destination.name == "B.jpg"
    else:
        assert upper.in_place and upper.note == CASE_ONLY
        assert upper.destination == upper.file.path


def test_a_destination_in_a_quarantine_folder_is_refused(world: MoveWorld) -> None:
    scanned(world, "a.jpg")
    plan = world.organize_plan(f"{QUARANTINE_FOLDER}/{{name}}{{ext}}")
    assert plan.files == ()
    assert [r.code for r in plan.refused] == ["in_quarantine"]


def test_read_only_and_disabled_roots_are_refused_once(world: MoveWorld) -> None:
    scanned(world, "a.jpg")
    for name in ("archive", "old"):
        world.write("kept.jpg", root=name)
    world.scan()
    repo = RootsRepo(world.db)
    world.db.execute("UPDATE roots SET read_only = 1 WHERE id = ?", (world.root("archive").id,))
    repo.set_enabled(world.root("old").id, False)
    everything = [r.id for r in repo.list()]
    plan = world.organize_plan(root_ids=everything)
    assert [p.file.rel_path.as_posix() for p in plan.files] == ["a.jpg"]
    assert sorted(r.code for r in plan.refused) == ["root_disabled", "root_read_only"]
    default = world.organize_plan()  # enabled roots only
    assert [r.code for r in default.refused] == ["root_read_only"]


def test_chosen_roots_and_media_types(world: MoveWorld) -> None:
    scanned(world, "a.jpg", "clip.mp4")
    world.write("song.mp3", root="music")
    world.scan()
    only_photos = world.organize_plan(root_ids=[world.root().id])
    assert {p.file.rel_path.name for p in only_photos.files} == {"a.jpg", "clip.mp4"}
    videos = world.organize_plan(media_types={MediaType.VIDEO})
    assert [p.file.rel_path.name for p in videos.files] == ["clip.mp4"]


def test_planning_twice_gives_the_same_plan_and_changes_nothing(world: MoveWorld) -> None:
    scanned(world, "x/a.jpg", "y/a.jpg", "صور/صورة.jpg", "😀 emoji.jpg")
    world.write("sorted/2020/a.jpg", b"there")
    before = everything_below(world.root().path)
    first, second = world.organize_plan(), world.organize_plan()
    assert first == second
    assert everything_below(world.root().path) == before
    assert world.count_rows("operations") == 0
