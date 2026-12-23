"""How many files are read at a time never changes what is found."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from mediasift.api import Library
from mediasift.core import storage
from mediasift.core.config import JobSettings, Settings
from mediasift.db.connection import Database


@pytest.fixture(autouse=True)
def usual_profile() -> Iterator[None]:
    yield
    storage.configure()


@pytest.fixture(scope="module")
def folders(tmp_path_factory: pytest.TempPathFactory, small_scene: Image.Image) -> list[Path]:
    """Two folders with pictures, copies, re-saved copies, a corrupt picture and an odd one."""
    top = tmp_path_factory.mktemp("profiles")
    roots = [top / "one", top / "two"]
    for number, root in enumerate(roots):
        for index in range(12):
            folder = root / f"{index % 3}"
            folder.mkdir(parents=True, exist_ok=True)
            picture = small_scene.rotate(index * 25)
            picture.save(folder / f"{index}.jpg", quality=95 if number else 60)
            picture.save(folder / f"{index} copy.png")
        (root / "broken.jpg").write_bytes(b"\xff\xd8 not a picture" * 50)
    return roots


def found(library: Path, folders: list[Path], jobs: JobSettings) -> dict[str, list[Any]]:
    """Everything a run stores, without the times it ran at."""
    with Library.open(library, settings=Settings(jobs=jobs)) as opened:
        for folder in folders:
            opened.add_root(folder)
        opened.scan()
        opened.find_exact()
        opened.find_similar()
    with Database.open(library, write=False) as db:
        return {
            "features": db.execute(
                "SELECT file_id, feature, version, value, status, error FROM features"
                " ORDER BY file_id, feature"
            ).fetchall(),
            "metadata": db.execute(
                "SELECT file_id, width, height, codec FROM metadata ORDER BY file_id"
            ).fetchall(),
            "members": db.execute(
                "SELECT g.kind, m.* FROM match_members m JOIN match_groups g ON g.id = m.group_id"
                " ORDER BY m.group_id, m.file_id"
            ).fetchall(),
        }


def test_every_profile_finds_the_same(tmp_path: Path, folders: list[Path]) -> None:
    usual = found(tmp_path / "workers", folders, JobSettings(workers=8))
    assert all(usual.values())
    for profile in storage.PROFILES:
        assert found(tmp_path / profile, folders, JobSettings(profile=profile)) == usual


def test_the_profile_of_the_settings_file_is_used(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "config.toml").write_text('[jobs]\nprofile = "hdd"\n', encoding="utf-8")
    with Library.open(library):
        assert storage.Disks().of(tmp_path).kind is storage.StorageKind.HDD
    with Library.open(tmp_path / "other"):  # the next library has its own
        assert storage.Disks("auto").of(tmp_path) == storage.Disks().of(tmp_path)
