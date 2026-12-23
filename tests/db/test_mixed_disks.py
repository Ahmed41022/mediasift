"""Files that will be read come from several slow disks in turn, and from others by id."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from mediasift.core.storage import Disk, StorageKind
from mediasift.core.types import FileRecord, Root
from mediasift.db import files as files_module
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from tests.db.conftest import AddFiles

HDD, SSD = StorageKind.HDD, StorageKind.SSD
PAGE = 4


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Roots named "one", "two"... are on hard disks of their own, "fast..." on SSDs, as is
    "photos", which ``add_files`` always makes; the folders asked about."""
    seen: list[str] = []

    class Disks:
        def of(self, folder: Path) -> Disk:
            seen.append(folder.name)
            return Disk(
                SSD if folder.name.startswith(("fast", "photos")) else HDD, folder.name.split()[0]
            )

    monkeypatch.setattr(files_module, "Disks", Disks)
    return seen


@pytest.fixture
def features(db: Database) -> FeaturesRepo:
    return FeaturesRepo(db)


def lacking(features: FeaturesRepo) -> list[int]:
    return [record.id for record in features.iter_lacking("full", 1, page_size=PAGE)]


def many(add_files: AddFiles, to: Root, count: int) -> list[FileRecord]:
    return add_files(*(f"{n}.jpg" for n in range(count)), to=to)


def test_two_hard_disks_are_taken_in_turn(
    features: FeaturesRepo, add_files: AddFiles, make_root: Callable[[str], Root], asked: list[str]
) -> None:
    first = [r.id for r in many(add_files, make_root("one"), 15)]
    second = [r.id for r in many(add_files, make_root("two"), 9)]
    same_disk = [r.id for r in many(add_files, make_root("one more"), 2)]
    found = lacking(features)
    assert found[:PAGE] == first[:PAGE]
    turns = found[PAGE : PAGE + 18]
    assert turns[0::2] == first[PAGE : PAGE + 9] and turns[1::2] == second
    assert found[PAGE + 18 :] == [*first[PAGE + 9 :], *same_disk]
    assert asked == ["photos", "one", "two", "one more"]


def test_storing_while_two_disks_are_read(
    features: FeaturesRepo, add_files: AddFiles, make_root: Callable[[str], Root], asked: list[str]
) -> None:
    records = [*many(add_files, make_root("one"), 11), *many(add_files, make_root("two"), 13)]
    seen = []
    for record in features.iter_lacking("full", 1, page_size=PAGE):
        seen.append(record.id)
        sig = record.signature
        features.put_many([FeatureValue(record.id, "full", 1, b"x", sig.size, sig.mtime_ns)])
    assert sorted(seen) == [record.id for record in records]
    assert lacking(features) == []


@pytest.mark.parametrize("names", [("one", "one more"), ("fast", "faster"), ("one",)])
def test_nothing_changes_where_nothing_is_gained(
    features: FeaturesRepo,
    add_files: AddFiles,
    make_root: Callable[[str], Root],
    asked: list[str],
    names: tuple[str, ...],
) -> None:
    ids = [r.id for name in names for r in many(add_files, make_root(name), 7)]
    assert lacking(features) == ids


def test_no_disk_is_asked_for_a_few_files(
    features: FeaturesRepo, add_files: AddFiles, make_root: Callable[[str], Root], asked: list[str]
) -> None:
    ids = [many(add_files, make_root(name), 1)[0].id for name in ("one", "two", "three")]
    assert lacking(features) == ids
    assert asked == []
