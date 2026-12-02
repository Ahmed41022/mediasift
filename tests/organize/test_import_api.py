"""Importing through the facade: a generated card, dry run, import, again, undo."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.api import ImportInfo, ImportPlanInfo, Library
from mediasift.core.errors import ConfigError, LibraryError, SafetyError
from tests.actions.move_kit import everything_below, files_below, temp_copies
from tests.media.tree import Expected, build_tree

TEMPLATE = "{type}/{year}/{name}{ext}"


@pytest.fixture
def card(tmp_path: Path) -> Expected:
    return build_tree(tmp_path / "card")


@pytest.fixture
def photos(tmp_path: Path, card: Expected) -> Path:
    """A library folder that already holds one picture of the card, under another name."""
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "kept from last year.jpg").write_bytes(card.media_paths[0].read_bytes())
    (folder / "own.jpg").write_bytes(b"a picture of the library's own")
    return folder


@pytest.fixture
def library(tmp_path: Path, photos: Path) -> Iterator[Library]:
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(photos)
        lib.scan()
        yield lib


def contents(paths: list[Path]) -> set[str]:
    return {hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def test_dry_run_import_again_undo(library: Library, card: Expected, photos: Path) -> None:
    target = photos / "Imported"
    card_before, photos_before = everything_below(card.root), files_below(photos)
    on_card = [*card.media_paths, *card.empty_files]
    new_contents = contents(on_card) - contents([card.media_paths[0]])

    plan = library.import_plan(card.root, target, TEMPLATE)
    assert isinstance(plan, ImportPlanInfo)
    assert everything_below(card.root) == card_before
    assert files_below(photos) == photos_before and library.history() == ()
    assert plan == library.import_plan(card.root, target, TEMPLATE)
    assert len(plan.files) == len(new_contents)
    assert len(plan.files) + len(plan.known) == len(on_card)
    assert {k.code for k in plan.known} == {"in_library", "in_source"}
    assert {k.match for k in plan.known if k.code == "in_library"} == {
        photos / "kept from last year.jpg"
    }
    for file in plan.files:
        assert file.destination.is_relative_to(target)
        assert file.date_source in {"exif", "container", "filename", "modified"}

    done_plan, done = library.import_files(card.root, target, TEMPLATE)
    assert isinstance(done, ImportInfo) and done_plan == plan
    assert done.state == "done" and done.count("done") == len(plan.files)
    assert done.stopped is None and done.not_reached == 0
    assert contents([r.stored for r in done.results if r.stored]) == new_contents
    assert everything_below(card.root) == card_before  # the card is only read

    again = library.import_plan(card.root, target, TEMPLATE)
    assert again.files == () and len(again.known) == len(on_card)

    undone = library.undo()
    assert undone.undone_session == done.session_id and undone.state == "done"
    assert files_below(photos) == photos_before
    assert everything_below(card.root) == card_before
    assert temp_copies(photos) == []
    [imported, undo] = sorted(library.history(), key=lambda s: s.id)
    assert (imported.kind, imported.state) == ("import", "undone")
    assert imported.summary["source"] == str(plan.source)
    assert undo.kind == "undo"
    assert len(library.import_plan(card.root, target, TEMPLATE).files) == len(new_contents)


def test_errors_say_what_is_wrong(library: Library, card: Expected, photos: Path) -> None:
    with pytest.raises(SafetyError, match="organize it instead"):
        library.import_plan(photos, photos / "x")
    with pytest.raises(SafetyError, match="folder first"):
        library.import_plan(card.root, card.root / "x")
    with pytest.raises(ConfigError):
        library.import_plan(card.root, photos / "x", "{year}/{name}")  # no extension
    with pytest.raises(ConfigError):
        library.import_plan(card.root, photos / "x", media_types=["pictures"])


def test_media_types_choose_the_files(library: Library, card: Expected, photos: Path) -> None:
    plan = library.import_plan(card.root, photos / "x", media_types=["video"])
    looked_at = [f.source for f in plan.files] + [k.source for k in plan.known]
    assert {path.suffix.lower() for path in looked_at} == {".mp4", ".mov"}
    assert {f.source.suffix.lower() for f in plan.files} == {".mp4"}  # the .MOV is a copy


def test_a_reader_can_plan_but_not_import(
    tmp_path: Path, library: Library, card: Expected, photos: Path
) -> None:
    library.close()
    with Library.open(tmp_path / "lib", write=False) as reader:
        assert reader.import_plan(card.root, photos / "x").files  # planning only reads
        with pytest.raises(LibraryError, match="reading only"):
            reader.import_files(card.root, photos / "x")
