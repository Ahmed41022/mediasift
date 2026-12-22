"""Planning an import: what is new, what is known, where it goes. Nothing changes."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from mediasift.core.errors import SafetyError
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.core.types import MediaMetadata, MediaType
from mediasift.db.features import FeaturesRepo
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.organize.importing import IN_LIBRARY, IN_SOURCE, ImportPlan
from mediasift.organize.templates import MUSIC_TEMPLATE
from mediasift.readers.registry import default_readers
from tests.actions.conftest import make_folder_link
from tests.actions.import_kit import ImportWorld
from tests.actions.move_kit import everything_below
from tests.actions.test_plan_world import MTIME
from tests.media.images import build_exif, save_jpeg, scene


@pytest.fixture
def world(tmp_path: Path) -> Iterator[ImportWorld]:
    made = ImportWorld(tmp_path)
    yield made
    made.close()


def new_names(plan: ImportPlan) -> list[str]:
    return [planned.file.rel_path.as_posix() for planned in plan.files]


def destinations(plan: ImportPlan, world: ImportWorld) -> list[str]:
    return [p.destination.relative_to(world.target()).as_posix() for p in plan.files]


# --- dry run --------------------------------------------------------------------------


def test_planning_changes_nothing_anywhere(world: ImportWorld) -> None:
    world.put("DCIM/a.jpg", b"one")
    world.put("DCIM/b.jpg", b"two")
    world.write("sorted/2020/a.jpg", b"already there")  # listed, never touched
    world.scan()
    card, library = everything_below(world.card()), everything_below(world.root().path)
    plan = world.import_plan()
    assert plan == world.import_plan()
    assert everything_below(world.card()) == card
    assert everything_below(world.root().path) == library
    assert world.count_rows("op_sessions") == world.count_rows("operations") == 0
    assert destinations(plan, world) == ["2020/a (2).jpg", "2020/b.jpg"]
    assert plan.source == world.card() and plan.target == world.target()


def test_files_come_in_a_stable_order_with_dates_and_names(world: ImportWorld) -> None:
    for rel in ["z/b.jpg", "a/c.mp4", "a/b.JPG", "IMG_20190105_101500.jpg"]:
        world.put(rel, rel.encode())
    plan = world.import_plan("{year}/{type}/{name}{ext}")
    assert new_names(plan) == ["IMG_20190105_101500.jpg", "a/b.JPG", "a/c.mp4", "z/b.jpg"]
    assert destinations(plan, world) == [
        "2019/image/IMG_20190105_101500.jpg",
        "2020/image/b.jpg",  # the template writes extensions in lower case
        "2020/video/c.mp4",
        "2020/image/b (2).jpg",  # names that differ only in case are one name on Windows
    ]
    assert [p.date.source.value for p in plan.files] == ["filename", *["modified"] * 3]


def test_exif_dates_are_read_from_the_card(world: ImportWorld) -> None:
    taken = datetime(2018, 7, 1, 9, 30)
    save_jpeg(scene(5, (160, 120)), world.card("DCIM/DSC_0001.jpg"), exif=build_exif(taken=taken))
    plan = world.import_plan("{year}/{month:02}/{name}{ext}", readers=default_readers())
    [planned] = plan.files
    assert planned.date.source.value == "exif" and planned.date.local == taken
    assert destinations(plan, world) == ["2018/07/DSC_0001.jpg"]
    without = world.import_plan("{year}/{month:02}/{name}{ext}")
    assert without.files[0].date.source.value == "modified"


def test_music_is_placed_by_its_tags(world: ImportWorld) -> None:
    world.put("DCIM/1.mp3", b"song")
    world.put("DCIM/2.mp3", b"no tags")

    class Tags:
        """Stands in for the sound reader: the import only needs what a reader says."""

        name, version, extensions = "tags", 1, frozenset({".mp3"})

        def available(self) -> bool:
            return True

        def read_metadata(self, path: Path) -> MediaMetadata:
            if path.name == "2.mp3":
                return MediaMetadata()
            return MediaMetadata(artist="فيروز", album="القدس", title="زهرة المدائن", track="3/9")

        def load_image(self, path: Path, max_side: int) -> Image.Image:
            raise NotImplementedError

    plan = world.import_plan(MUSIC_TEMPLATE, readers=[Tags()])
    assert destinations(plan, world) == [
        "فيروز/القدس/03 زهرة المدائن.mp3",
        "Unknown artist/Unknown album/2.mp3",
    ]


def test_only_media_files_and_not_hidden_or_system_folders(world: ImportWorld) -> None:
    world.put("DCIM/a.jpg", b"1")
    world.put("DCIM/notes.txt", b"2")
    world.put("DCIM/.thumbnails/t.jpg", b"3")
    world.put(f"{QUARANTINE_FOLDER}/x/q.jpg", b"4")
    world.put("System Volume Information/s.jpg", b"5")
    world.put(".hidden.jpg", b"6")
    plan = world.import_plan()
    assert new_names(plan) == ["DCIM/a.jpg"]
    assert world.import_plan(media_types={MediaType.VIDEO}).files == ()


def test_links_on_the_card_are_not_followed(world: ImportWorld) -> None:
    world.put("DCIM/a.jpg", b"1")
    elsewhere = world.folder / "elsewhere"
    (elsewhere / "far.jpg").parent.mkdir(parents=True)
    (elsewhere / "far.jpg").write_bytes(b"far")
    make_folder_link(world.card("linked"), elsewhere)
    assert new_names(world.import_plan()) == ["DCIM/a.jpg"]


def test_arabic_and_emoji_names(world: ImportWorld) -> None:
    rels = ["رحلة/شاطئ.jpg", "😀/My Holiday ✈ 2020 😀.jpg"]
    for number, rel in enumerate(rels):
        world.put(rel, f"picture {number}".encode())
    plan = world.import_plan(target=world.path("مرتب ✈"))
    assert sorted(p.destination.name for p in plan.files) == sorted(Path(r).name for r in rels)
    assert all(p.destination.parent == world.path("مرتب ✈/2020") for p in plan.files)


# --- known content --------------------------------------------------------------------


def test_content_found_by_a_scan_is_known(world: ImportWorld) -> None:
    world.write("old/kept.jpg", b"same bytes")
    world.write("old/other.jpg", b"same size!")  # same size, other content
    world.scan()
    world.put("DCIM/a.jpg", b"same bytes")
    world.put("DCIM/b.jpg", b"new picture")
    plan = world.import_plan()
    assert new_names(plan) == ["DCIM/b.jpg"]
    [known] = plan.known
    assert (known.code, known.match) == (IN_LIBRARY, world.path("old/kept.jpg"))
    assert known.file_id == world.record("old/kept.jpg").id
    assert known.file.full_hash is not None


def test_library_hashes_are_computed_only_for_the_same_size_and_kept(world: ImportWorld) -> None:
    world.write("old/kept.jpg", b"same bytes")
    world.write("old/bigger.jpg", b"a different size")
    world.scan()
    world.put("DCIM/a.jpg", b"same bytes")
    world.import_plan()
    features = FeaturesRepo(world.db)
    kept, bigger = world.record("old/kept.jpg").id, world.record("old/bigger.jpg").id
    assert features.get(kept, FEATURE_FULL, FULL_VERSION) is not None
    assert features.get(bigger, FEATURE_FULL, FULL_VERSION) is None


def test_a_file_without_a_size_twin_is_not_hashed(world: ImportWorld) -> None:
    world.put("DCIM/a.jpg", b"unique size here")
    [planned] = world.import_plan().files
    assert planned.file.full_hash is None


def test_a_changed_or_missing_library_file_does_not_count(world: ImportWorld) -> None:
    world.write("old/changed.jpg", b"picture one")
    world.write("old/gone.jpg", b"picture two")
    world.scan()
    world.put("DCIM/a.jpg", b"picture one")
    world.put("DCIM/b.jpg", b"picture two")
    assert len(world.import_plan().known) == 2  # their hashes are stored now
    # Edited or deleted outside MediaSift, not scanned since: the stored hashes are stale.
    world.write("old/changed.jpg", b"picture 1!!", mtime_ns=MTIME + 10**9)
    os.remove(world.path("old/gone.jpg"))
    plan = world.import_plan()
    assert new_names(plan) == ["DCIM/a.jpg", "DCIM/b.jpg"] and plan.known == ()


def test_files_of_a_disabled_root_do_not_count(world: ImportWorld) -> None:
    world.write("x.jpg", b"elsewhere", root="archive")
    world.scan()
    world.db.execute("UPDATE roots SET enabled = 0 WHERE id = ?", (world.root("archive").id,))
    world.put("a.jpg", b"elsewhere")
    assert new_names(world.import_plan()) == ["a.jpg"]


def test_copies_on_the_card_are_imported_once(world: ImportWorld) -> None:
    world.put("DCIM/a.jpg", b"twice")
    world.put("Backup/a copy.jpg", b"twice")
    world.put("DCIM/c.jpg", b"other")
    plan = world.import_plan()
    assert new_names(plan) == ["Backup/a copy.jpg", "DCIM/c.jpg"]
    [known] = plan.known
    assert known.code == IN_SOURCE and known.match == world.card("Backup/a copy.jpg")
    assert known.file.path == world.card("DCIM/a.jpg")


# --- refusals -------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["photos", "photos/DCIM"])
def test_a_source_in_the_library_is_refused(world: ImportWorld, where: str) -> None:
    world.write("DCIM/a.jpg")
    with pytest.raises(SafetyError) as caught:
        world.import_plan(source=world.folder / where)
    assert caught.value.code == "source_in_library"


def test_a_missing_source_or_a_file_is_refused(world: ImportWorld) -> None:
    with pytest.raises(SafetyError) as caught:
        world.import_plan(source=world.folder / "nowhere")
    assert caught.value.code == "missing"
    with pytest.raises(SafetyError) as caught:
        world.import_plan(source=world.put("a.jpg"))
    assert caught.value.code == "not_regular"


def test_a_library_folder_inside_the_source_is_not_walked(world: ImportWorld) -> None:
    world.put("a.jpg", b"new")
    world.put("inner/b.jpg", b"in the library")
    world.root("card/inner")
    plan = world.import_plan()
    assert new_names(plan) == ["a.jpg"]
    assert [(r.code, r.path) for r in plan.refused] == [
        ("library_folder", world.root("card/inner").path)
    ]


def test_a_read_only_target_root_is_refused(world: ImportWorld) -> None:
    world.put("a.jpg")
    world.root()
    world.db.execute("UPDATE roots SET read_only = 1")
    with pytest.raises(SafetyError) as caught:
        world.import_plan()
    assert caught.value.code == "target_read_only"


def test_a_target_outside_the_library_is_refused(world: ImportWorld) -> None:
    world.put("a.jpg")
    with pytest.raises(SafetyError) as caught:
        world.import_plan(target=world.folder / "loose")
    assert caught.value.code == "target_outside_root"
