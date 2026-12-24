"""A live server of the phone page on 127.0.0.1, with a generated library behind it."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.web.support import (
    Desk,
    build_films,
    build_photos,
    copy_photos,
    find_films,
    find_photos,
    open_desk,
)


@pytest.fixture(scope="session")
def photos(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generated pictures. Copy the folder; do not change it."""
    return build_photos(tmp_path_factory.mktemp("photos") / "Photos")


@pytest.fixture(scope="session")
def films(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generated videos and sounds (needs ffmpeg). Copy the folder; do not change it."""
    base = tmp_path_factory.mktemp("films")
    return build_films(base / "Films", base / "work")


@pytest.fixture
def desk(photos: Path, tmp_path: Path) -> Iterator[Desk]:
    """A running server, the thread that owns the writing library, and a clock to turn."""
    copy_photos(photos, tmp_path / "Photos")
    with open_desk(tmp_path / "lib", tmp_path / "Photos", find_photos) as desk:
        yield desk


@pytest.fixture
def film_desk(films: Path, tmp_path: Path) -> Iterator[Desk]:
    """The same with videos and sounds."""
    shutil.copytree(films, tmp_path / "Films")
    with open_desk(tmp_path / "lib", tmp_path / "Films", find_films) as desk:
        yield desk


@pytest.fixture(scope="module")
def shared_desk(photos: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Desk]:
    """One desk for all tests of a module that decide nothing. Take it with ``as_new``."""
    base = tmp_path_factory.mktemp("shared")
    copy_photos(photos, base / "Photos")
    with open_desk(base / "lib", base / "Photos", find_photos) as desk:
        yield desk
