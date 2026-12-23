"""Phone pairs found by name in one folder: Live Photos and edited copies."""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

import pytest

from mediasift.core.types import FileRecord, FileStatus, MediaMetadata, Root
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.match.pairs import (
    LIVE_PHOTO_MAX_MS,
    Companion,
    Pair,
    PairKind,
    Role,
    companions,
    find_pairs,
    pairs_near,
)
from mediasift.organize.metadata import ensure_metadata
from mediasift.readers.video import VideoReader
from tests.match.library import Library
from tests.media.phone import (
    PhonePair,
    edited_pair,
    fake_live_photo,
    fake_movie,
    live_photo,
    requires_ffmpeg,
    still_bytes,
)

LIVE = PairKind.LIVE_PHOTO
EDITED = PairKind.EDITED


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "phone")


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def ids(lib: Library, root: Root) -> dict[str, int]:
    return {rel: record.id for rel, record in lib.index(root).items()}


def pairs_of(lib: Library, root: Root) -> set[tuple[PairKind, str, str]]:
    """Every pair of the root, by relative names."""
    records = lib.records(root)
    names = {record.id: rel for rel, record in records.items()}
    found = pairs_near(lib.db, [record.id for record in records.values()])
    return {(pair.kind, names[pair.first], names[pair.second]) for pair in found}


def store_metadata(lib: Library, record: FileRecord, **values: Any) -> None:
    sig = record.signature
    value = MetadataValue(record.id, "test", 1, MediaMetadata(**values), sig.size, sig.mtime_ns)
    MetadataRepo(lib.db).put_many([value])


# --- Live Photos --------------------------------------------------------------------


def test_a_live_photo_is_a_still_and_its_movie(lib: Library, root: Root) -> None:
    fake_live_photo(root.path / "DCIM", "IMG_0001")
    found = ids(lib, root)
    still, motion = found["DCIM/IMG_0001.JPG"], found["DCIM/IMG_0001.MOV"]

    result = companions(lib.db, [still, motion])

    assert result == {
        still: (Companion(motion, LIVE, Role.MOTION),),
        motion: (Companion(still, LIVE, Role.PRIMARY),),
    }


@pytest.mark.parametrize("still_ext", [".HEIC", ".heif", ".jpg", ".JPEG"])
def test_every_still_format_pairs(lib: Library, root: Root, still_ext: str) -> None:
    fake_live_photo(root.path, "IMG_0002", still_ext=still_ext)
    lib.index(root)
    assert pairs_of(lib, root) == {(LIVE, f"IMG_0002{still_ext}", "IMG_0002.MOV")}


def test_other_extensions_are_not_live_photos(lib: Library, root: Root) -> None:
    fake_live_photo(root.path, "IMG_0003", still_ext=".png", motion_ext=".mp4")
    fake_live_photo(root.path / "b", "IMG_0004", still_ext=".png")
    fake_live_photo(root.path / "c", "IMG_0005", motion_ext=".mp4")
    lib.index(root)
    assert pairs_of(lib, root) == set()


def test_names_compare_by_nfc_and_casefold(lib: Library, root: Root) -> None:
    decomposed = unicodedata.normalize("NFD", "Café")
    write(root.path / f"{decomposed}.jpg", still_bytes(1))
    write(root.path / "CAFÉ.mov", fake_movie(1))
    write(root.path / "img_0001.jpeg", still_bytes(2))
    write(root.path / "IMG_0001.Mov", fake_movie(2))
    write(root.path / "صورة العائلة.HEIC", still_bytes(3))
    write(root.path / "صورة العائلة.mov", fake_movie(3))
    lib.index(root)
    assert pairs_of(lib, root) == {
        (LIVE, f"{decomposed}.jpg", "CAFÉ.mov"),
        (LIVE, "img_0001.jpeg", "IMG_0001.Mov"),
        (LIVE, "صورة العائلة.HEIC", "صورة العائلة.mov"),
    }


def test_files_in_different_folders_or_roots_are_not_pairs(
    tmp_path: Path, lib: Library, root: Root
) -> None:
    write(root.path / "a" / "IMG_0001.JPG", still_bytes(1))
    write(root.path / "b" / "IMG_0001.MOV", fake_movie(1))
    write(root.path / "IMG_0001.MOV", fake_movie(2))
    write(root.path / "a" / "deeper" / "IMG_0001.MOV", fake_movie(3))
    other = lib.add_root(tmp_path / "other")
    write(other.path / "a" / "IMG_0001.MOV", fake_movie(4))
    lib.index(other)
    assert len(lib.index(root)) == 4
    assert pairs_of(lib, root) == set()
    assert pairs_of(lib, other) == set()


def test_a_long_movie_with_the_same_name_is_not_a_live_photo(lib: Library, root: Root) -> None:
    fake_live_photo(root.path / "short", "IMG_0001", seed=1)
    fake_live_photo(root.path / "edge", "IMG_0001", seed=2)
    fake_live_photo(root.path / "long", "IMG_0001", seed=3)
    records = lib.index(root)
    store_metadata(lib, records["short/IMG_0001.MOV"], duration_ms=2_900)
    store_metadata(lib, records["edge/IMG_0001.MOV"], duration_ms=LIVE_PHOTO_MAX_MS)
    store_metadata(lib, records["long/IMG_0001.MOV"], duration_ms=LIVE_PHOTO_MAX_MS + 1)
    assert pairs_of(lib, root) == {
        (LIVE, "short/IMG_0001.JPG", "short/IMG_0001.MOV"),
        (LIVE, "edge/IMG_0001.JPG", "edge/IMG_0001.MOV"),
    }


def test_content_identifiers_that_differ_rule_a_pair_out(lib: Library, root: Root) -> None:
    for folder in ("same", "differ", "one_known"):
        fake_live_photo(root.path / folder, "IMG_0001")
    records = lib.index(root)

    def tag(rel: str, identifier: str) -> None:
        store_metadata(lib, records[rel], extra={"content_identifier": identifier})

    tag("same/IMG_0001.JPG", "A-1")
    tag("same/IMG_0001.MOV", "A-1")
    tag("differ/IMG_0001.JPG", "A-1")
    tag("differ/IMG_0001.MOV", "B-2")
    tag("one_known/IMG_0001.MOV", "C-3")
    assert pairs_of(lib, root) == {
        (LIVE, "same/IMG_0001.JPG", "same/IMG_0001.MOV"),
        (LIVE, "one_known/IMG_0001.JPG", "one_known/IMG_0001.MOV"),
    }


def test_metadata_of_an_older_version_of_the_file_does_not_count(lib: Library, root: Root) -> None:
    fake_live_photo(root.path, "IMG_0001")
    record = lib.index(root)["IMG_0001.MOV"]
    sig = record.signature
    stale = MediaMetadata(duration_ms=60_000)
    MetadataRepo(lib.db).put_many(
        [MetadataValue(record.id, "test", 1, stale, sig.size + 1, sig.mtime_ns)]
    )
    assert pairs_of(lib, root) == {(LIVE, "IMG_0001.JPG", "IMG_0001.MOV")}


def test_a_still_saved_twice_pairs_with_the_one_movie(lib: Library, root: Root) -> None:
    fake_live_photo(root.path, "IMG_0001", still_ext=".HEIC")
    write(root.path / "IMG_0001.JPG", still_bytes(9))
    found = ids(lib, root)
    motion = found["IMG_0001.MOV"]
    stills = sorted([found["IMG_0001.HEIC"], found["IMG_0001.JPG"]])
    assert companions(lib.db, [motion]) == {
        motion: tuple(Companion(still, LIVE, Role.PRIMARY) for still in stills)
    }


# --- edited copies ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("style", "edited_name"), [("apple", "IMG_E1234.JPG"), ("google", "IMG_1234-edited.JPG")]
)
def test_an_edited_copy_beside_its_original(
    lib: Library, root: Root, style: str, edited_name: str
) -> None:
    edited_pair(root.path, 1234, style=style)
    found = ids(lib, root)
    original, edited = found["IMG_1234.JPG"], found[edited_name]
    assert companions(lib.db, [original, edited]) == {
        original: (Companion(edited, EDITED, Role.EDITED),),
        edited: (Companion(original, EDITED, Role.ORIGINAL),),
    }


def test_edited_names_ignore_case_and_extension(lib: Library, root: Root) -> None:
    write(root.path / "img_0042.heic", still_bytes(1))
    write(root.path / "IMG_E0042.JPG", still_bytes(2))
    write(root.path / "Beach.jpg", still_bytes(3))
    write(root.path / "beach-EDITED.png", still_bytes(4))
    lib.index(root)
    assert pairs_of(lib, root) == {
        (EDITED, "img_0042.heic", "IMG_E0042.JPG"),
        (EDITED, "Beach.jpg", "beach-EDITED.png"),
    }


def test_slow_motion_exports_follow_the_apple_rule(lib: Library, root: Root) -> None:
    write(root.path / "IMG_0100.MOV", fake_movie(1))
    write(root.path / "IMG_E0100.MOV", fake_movie(2))
    lib.index(root)
    assert pairs_of(lib, root) == {(EDITED, "IMG_0100.MOV", "IMG_E0100.MOV")}


def test_an_edited_live_photo_is_two_live_photos_and_two_edited_pairs(
    lib: Library, root: Root
) -> None:
    fake_live_photo(root.path, "IMG_0007", seed=1, still_ext=".HEIC")
    fake_live_photo(root.path, "IMG_E0007", seed=2, still_ext=".HEIC")
    lib.index(root)
    assert pairs_of(lib, root) == {
        (LIVE, "IMG_0007.HEIC", "IMG_0007.MOV"),
        (LIVE, "IMG_E0007.HEIC", "IMG_E0007.MOV"),
        (EDITED, "IMG_0007.HEIC", "IMG_E0007.HEIC"),
        (EDITED, "IMG_0007.MOV", "IMG_E0007.MOV"),
    }


def test_not_edited_pairs(lib: Library, root: Root) -> None:
    write(root.path / "IMG_0200.JPG", still_bytes(1))
    write(root.path / "IMG_E0200.MOV", fake_movie(1))  # another media type
    write(root.path / "-edited.jpg", still_bytes(2))  # no original name at all
    write(root.path / "IMG_E0300.JPG", still_bytes(3))  # no original beside it
    write(root.path / "DSC_E0400.JPG", still_bytes(4))  # not Apple's numbering
    write(root.path / "DSC_0400.JPG", still_bytes(5))
    write(root.path / "other" / "IMG_0300.JPG", still_bytes(6))  # another folder
    lib.index(root)
    assert pairs_of(lib, root) == set()


# --- which files take part ----------------------------------------------------------


def test_missing_files_and_disabled_roots_take_no_part(lib: Library, root: Root) -> None:
    fake_live_photo(root.path / "a", "IMG_0001")
    fake_live_photo(root.path / "b", "IMG_0001")
    found = ids(lib, root)
    lib.files.set_status([found["a/IMG_0001.MOV"]], FileStatus.MISSING)
    assert pairs_of(lib, root) == {(LIVE, "b/IMG_0001.JPG", "b/IMG_0001.MOV")}
    assert companions(lib.db, [found["a/IMG_0001.JPG"], found["a/IMG_0001.MOV"]]) == {}
    RootsRepo(lib.db).set_enabled(root.id, False)
    assert pairs_of(lib, root) == set()


def test_companions_of_unknown_ids_are_empty(lib: Library) -> None:
    assert companions(lib.db, [404]) == {}
    assert companions(lib.db, []) == {}


def test_find_pairs_is_pure_and_sorted(lib: Library, root: Root) -> None:
    fake_live_photo(root.path, "IMG_0002", seed=2)
    fake_live_photo(root.path, "IMG_0001", seed=1)
    edited_pair(root.path, 1)
    records = list(lib.index(root).values())
    found = find_pairs(records)
    assert found == sorted(found)
    assert find_pairs(list(reversed(records))) == found
    assert {pair.kind for pair in found} == {LIVE, EDITED}
    long_movie = {
        r.id: MediaMetadata(duration_ms=10_000) for r in records if r.rel_path.suffix == ".MOV"
    }
    assert all(p.kind is EDITED for p in find_pairs(records, long_movie))


def test_pair_roles() -> None:
    assert Pair(LIVE, 1, 2).roles == (Role.PRIMARY, Role.MOTION)
    assert Pair(EDITED, 1, 2).roles == (Role.ORIGINAL, Role.EDITED)


def test_each_file_alone_finds_its_companions(lib: Library, root: Root) -> None:
    """From either side of a pair, among other files of the folder and of other folders."""
    names = ("IMG_0001.HEIC", "img_0001.MOV", "IMG_E0001.JPG", "beach.jpg", "beach-edited.jpg")
    for rel in (*names, "IMG_E0002.JPG", "IMG_00011.JPG", "other/IMG_0001.JPG", "alone.jpg"):
        write(root.path / rel, b"x" + rel.encode())
    index = ids(lib, root)
    together = companions(lib.db, index.values())
    assert {index[name] for name in names} == set(together)
    for file_id in index.values():
        alone = companions(lib.db, [file_id])
        assert alone == ({file_id: together[file_id]} if file_id in together else {})


# --- the folder query ---------------------------------------------------------------


def test_names_in_one_folder_exactly(lib: Library, root: Root) -> None:
    for rel in ("top.jpg", "a/one.jpg", "a/two.MOV", "a/b/deep.jpg", "a0/next.jpg", "A b/x.jpg"):
        write(root.path / rel, b"x" + rel.encode())
    lib.index(root)

    def listed(folder: str) -> set[str]:
        found = lib.files.names_in_folder(root.id, Path(folder))
        records = lib.files.get_many(file_id for file_id, _ in found)
        assert all(records[file_id].rel_path == Path(folder, name) for file_id, name in found)
        return {name for _, name in found}

    assert listed("a") == {"one.jpg", "two.MOV"}
    assert listed("a/b") == {"deep.jpg"}
    assert listed(".") == {"top.jpg"}
    assert listed("A b") == {"x.jpg"}
    assert listed("nowhere") == set()


def test_names_in_folders_whose_keys_are_equal(lib: Library, root: Root) -> None:
    nfc, nfd = "Café", unicodedata.normalize("NFD", "Café")
    write(root.path / nfc / "one.jpg", b"1")
    write(root.path / nfd / "two.jpg", b"2")
    lib.index(root)
    assert [name for _, name in lib.files.names_in_folder(root.id, Path(nfc))] == ["one.jpg"]
    assert [name for _, name in lib.files.names_in_folder(root.id, Path(nfd))] == ["two.jpg"]


# --- with real movies ---------------------------------------------------------------


@pytest.fixture(scope="module")
def movies(tmp_path_factory: pytest.TempPathFactory) -> dict[str, PhonePair]:
    folder = tmp_path_factory.mktemp("movies")
    return {
        "tagged": live_photo(folder / "tagged", "IMG_0001", identifier="5D3C-AB"),
        "long": live_photo(folder / "long", "IMG_0001", seed=2, duration=7.0),
    }


@requires_ffmpeg
@pytest.mark.ffmpeg
def test_read_movies_decide_with_their_length(
    lib: Library, root: Root, movies: dict[str, PhonePair]
) -> None:
    for name, pair in movies.items():
        pair.copy_to(root.path / name)
    lib.index(root)
    assert ensure_metadata(lib.db, JobContext(), [VideoReader()]) == 2
    records = lib.records(root)
    tagged = MetadataRepo(lib.db).get(records["tagged/IMG_0001.MOV"].id)
    assert tagged is not None and tagged.extra["content_identifier"] == "5D3C-AB"
    assert pairs_of(lib, root) == {(LIVE, "tagged/IMG_0001.JPG", "tagged/IMG_0001.MOV")}
