"""Organizing through the facade: dry run, organize, undo is the identity on a generated library."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from mediasift.api import Library, OrganizeInfo, OrganizePlanInfo
from mediasift.core.errors import ConfigError, LibraryError, SafetyError
from mediasift.core.types import MediaMetadata
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from tests.actions.move_kit import everything_below, files_below, temp_copies
from tests.media.tree import Expected, build_tree

TEMPLATE = "{type}/{year}/{name}{ext}"


@pytest.fixture
def tree(tmp_path: Path) -> Expected:
    return build_tree(tmp_path / "media")


@pytest.fixture
def library(tmp_path: Path, tree: Expected) -> Iterator[Library]:
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(tree.root)
        lib.scan()
        lib.find_exact()
        yield lib


def ids(library: Library) -> dict[str, int]:
    """Every present file of the library by path."""
    files = FilesRepo(library._db)
    return {record.path.as_posix(): record.id for record in files.iter_present()}


def test_dry_run_organize_undo_is_the_identity(library: Library, tree: Expected) -> None:
    before_everything = everything_below(tree.root)
    before = files_below(tree.root)
    groups_before = ids(library)
    target = tree.root / "Organized"

    plan = library.organize_plan(target, TEMPLATE)
    assert isinstance(plan, OrganizePlanInfo)
    assert everything_below(tree.root) == before_everything  # the dry run changed nothing
    assert library.history() == ()
    assert plan == library.organize_plan(target, TEMPLATE)
    assert len(plan.moves) == len(tree.media_paths) + len(tree.empty_files)
    for file in plan.files:
        assert file.destination.is_relative_to(target)
        assert file.date_source in {"exif", "container", "filename", "modified"}

    done_plan, done = library.organize(target, TEMPLATE)
    assert isinstance(done, OrganizeInfo)
    assert done_plan == plan
    assert done.state == "done" and done.count("done") == len(plan.moves)
    for file in plan.moves:
        assert file.destination.exists() and not file.path.exists()
    assert ids(library).keys() != groups_before.keys()
    assert sorted(ids(library).values()) == sorted(groups_before.values())

    undone = library.undo()
    assert undone.undone_session == done.session_id and undone.state == "done"
    assert files_below(tree.root) == before
    assert ids(library) == groups_before
    assert temp_copies(tree.root) == []
    rescan = library.scan()
    assert (rescan.new, rescan.missing, rescan.moved) == (0, 0, 0)
    [organize, undo] = sorted(library.history(), key=lambda s: s.id)
    assert (organize.kind, organize.state) == ("organize", "undone")
    assert organize.summary["template"] == TEMPLATE
    assert undo.kind == "undo"


def test_organize_twice_finds_everything_in_place(library: Library, tree: Expected) -> None:
    target = tree.root / "Organized"
    library.organize(target, TEMPLATE)
    library.scan()
    again = library.organize_plan(target, TEMPLATE)
    assert again.moves == ()
    assert len(again.in_place) == len(tree.media_paths) + len(tree.empty_files)


def test_errors_say_what_is_wrong(library: Library, tmp_path: Path, tree: Expected) -> None:
    with pytest.raises(SafetyError, match="folder first"):
        library.organize_plan(tmp_path / "elsewhere")
    with pytest.raises(ConfigError):
        library.organize_plan(tree.root / "x", "{year}/{name}")  # no extension
    with pytest.raises(ConfigError):
        library.organize_plan(tree.root / "x", media_types=["pictures"])


def test_media_types_choose_the_files(library: Library, tree: Expected) -> None:
    plan = library.organize_plan(tree.root / "x", media_types=["video"])
    assert {Path(f.path).suffix.lower() for f in plan.files} == {".mp4", ".mov"}


def test_a_reader_cannot_organize(tmp_path: Path, library: Library, tree: Expected) -> None:
    library.close()
    with Library.open(tmp_path / "lib", write=False) as reader:
        assert reader.organize_plan(tree.root / "x").moves  # planning only reads
        with pytest.raises(LibraryError, match="reading only"):
            reader.organize(tree.root / "x")


def test_the_plan_shows_the_date_its_source_and_a_conflict(
    library: Library, tree: Expected
) -> None:
    named = tree.root / "IMG_20190305_101010.jpg"
    named.write_bytes(b"a picture")
    library.scan()
    record = next(r for r in FilesRepo(library._db).iter_present() if r.path == named)
    taken = MediaMetadata(taken_at=datetime(2021, 7, 1, 9, 0), taken_source="exif")
    MetadataRepo(library._db).put_many(
        [
            MetadataValue(
                record.id, "test", 1, taken, record.signature.size, record.signature.mtime_ns
            )
        ]
    )
    plan = library.organize_plan(tree.root / "x", "{year}/{name}{ext}")
    [file] = [f for f in plan.files if f.file_id == record.id]
    assert (file.date, file.date_source) == (datetime(2021, 7, 1, 9, 0), "exif")
    assert file.date_conflict == "the file name says 2019-03-05 10:10:10 (android camera)"
    assert file.destination == tree.root / "x" / "2021" / named.name
