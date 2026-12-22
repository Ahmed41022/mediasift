"""Shared fixtures: small generated media, built once per session."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from tests.media.images import scene


@pytest.fixture(scope="session")
def small_scene() -> Image.Image:
    """A 320x240 generated photo-like image (seed 1); treat it as read-only."""
    return scene(1, (320, 240))


@pytest.fixture(scope="session")
def sound_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generated library of ``tests/media/sound_library.py`` (needs ffmpeg). Copy it
    before changing anything."""
    from tests.media.sound_library import build_sounds

    base = tmp_path_factory.mktemp("sounds")
    return build_sounds(base / "media", base / "work")


@pytest.fixture(scope="session")
def tagged_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generated songs of ``tests/media/tag_library.py`` (needs ffmpeg). Copy them before
    changing anything."""
    from tests.media.tag_library import build_tagged

    base = tmp_path_factory.mktemp("tagged")
    return build_tagged(base / "media", base / "work")
