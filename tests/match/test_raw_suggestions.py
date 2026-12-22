"""Suggestions never set a camera's raw file against the developed picture beside it."""

from __future__ import annotations

from pathlib import Path

import pytest

from mediasift.core.types import RAW_EXTENSIONS, Choice, DecisionSource, MatchKind, Root
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.roots import RootsRepo
from mediasift.readers.raw import RawReader
from tests.match.library import Library
from tests.match.test_pair_suggestions import decided, store, suggest

KIND = MatchKind.SIMILAR_IMAGE


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "camera")


def group_of(lib: Library, root: Root, *names: str) -> int:
    """A stored group of files with these names; what they hold plays no part here."""
    for name in names:
        path = root.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    return store(lib, KIND, list(lib.index(root).values()))


def test_the_jpeg_beside_a_kept_raw_file_stays_and_its_copies_go(lib: Library, root: Root) -> None:
    group = group_of(lib, root, "raw/DSC1.ARW", "jpg/DSC1.JPG", "sent/DSC1.jpg")
    suggest(lib, KIND, "DSC1.ARW")
    found = decided(lib, group)
    assert found["raw/DSC1.ARW"] == (Choice.KEEP, "picked by the test")
    assert found["jpg/DSC1.JPG"] == (
        Choice.KEEP,
        "the best developed picture beside DSC1.ARW",
    )
    assert found["sent/DSC1.jpg"] == (Choice.REMOVE, "duplicate of DSC1.ARW")


def test_the_raw_file_beside_a_kept_jpeg_stays_and_its_copy_goes(lib: Library, root: Root) -> None:
    group = group_of(lib, root, "DSC1.JPG", "DSC1.dng", "z/DSC1.dng")
    suggest(lib, KIND, "DSC1.JPG")
    found = decided(lib, group)
    assert found["DSC1.dng"] == (Choice.KEEP, "the raw file beside DSC1.JPG")
    assert found["z/DSC1.dng"][0] is Choice.REMOVE


def test_groups_of_one_sort_are_not_touched(lib: Library, root: Root) -> None:
    group = group_of(lib, root, "a.CR3", "b.NEF", "c.dng")
    suggest(lib, KIND, "a.CR3")
    assert [choice for choice, _ in decided(lib, group).values()].count(Choice.KEEP) == 1


def test_one_that_is_kept_already_is_enough(lib: Library, root: Root) -> None:
    group = group_of(lib, root, "DSC1.ARW", "a.JPG", "b.JPG")
    kept = lib.records(root)["b.JPG"].id
    MatchesRepo(lib.db).set_decisions(
        [Decision(group, kept, Choice.KEEP, DecisionSource.USER, "mine")]
    )
    # The user's file is the keeper; the raw one stays beside it, the other JPEG may go.
    suggest(lib, KIND, "DSC1.ARW")
    found = decided(lib, group)
    assert found["b.JPG"] == (Choice.KEEP, "mine")
    assert found["DSC1.ARW"] == (Choice.KEEP, "the raw file beside b.JPG")
    assert found["a.JPG"] == (Choice.REMOVE, "duplicate of b.JPG")


def test_what_the_user_gives_up_is_not_brought_back(lib: Library, root: Root) -> None:
    group = group_of(lib, root, "DSC1.ARW", "DSC1.JPG")
    gone = lib.records(root)["DSC1.JPG"].id
    MatchesRepo(lib.db).set_decisions(
        [Decision(group, gone, Choice.REMOVE, DecisionSource.USER, "mine")]
    )
    suggest(lib, KIND, "DSC1.ARW")
    assert decided(lib, group)["DSC1.JPG"] == (Choice.REMOVE, "mine")


def test_a_read_only_jpeg_counts_as_kept(tmp_path: Path, lib: Library, root: Root) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "old.JPG").write_bytes(b"old")
    frozen = RootsRepo(lib.db).add(archive, read_only=True)
    for name in ("DSC1.ARW", "DSC1.JPG"):
        (root.path / name).write_bytes(name.encode())
    records = [*lib.index(root).values(), *lib.index(frozen).values()]
    group = store(lib, KIND, records)
    suggest(lib, KIND, "DSC1.ARW")
    found = decided(lib, group)
    assert found["old.JPG"][0] is Choice.KEEP
    assert found["DSC1.JPG"] == (Choice.REMOVE, "duplicate of DSC1.ARW")


def test_the_reader_and_the_suggestions_know_the_same_raw_files() -> None:
    assert RawReader.extensions == RAW_EXTENSIONS
