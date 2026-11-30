"""The shared picture loader: off-thread decoding, cache, errors."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from mediasift.api import ImageData
from mediasift.gui.images import ImageLoader, to_qimage
from tests.gui.conftest import WAIT_MS
from tests.media.images import save_jpeg, scene


def test_to_qimage_keeps_the_pixels() -> None:
    data = ImageData(2, 1, bytes([255, 0, 0, 0, 0, 255]))
    image = to_qimage(data)
    assert (image.width(), image.height()) == (2, 1)
    assert image.pixelColor(0, 0).red() == 255 and image.pixelColor(1, 0).blue() == 255


def test_loads_once_then_answers_from_the_cache(qtbot: QtBot, tmp_path: Path) -> None:
    path = save_jpeg(scene(1, (400, 300)), tmp_path / "a.jpg")
    loader = ImageLoader()
    loaded: list[object] = []
    loader.loaded.connect(lambda key, image: loaded.append(key))
    with qtbot.waitSignal(loader.loaded, timeout=WAIT_MS) as got:
        key = loader.request(path, 100)
    assert got.args[0] == key and got.args[1].width() == 100
    assert loader.request(path, 100) == key  # cached: no second decode
    loader.wait()
    qtbot.wait(50)
    assert loaded == [key]
    cached = loader.cached(path, 100)
    assert cached is not None and cached.width() == 100


def test_the_cache_keeps_the_most_recent(qtbot: QtBot, tmp_path: Path) -> None:
    paths = [save_jpeg(scene(i, (64, 64)), tmp_path / f"{i}.jpg") for i in range(3)]
    loader = ImageLoader(capacity=2)
    for path in paths:
        with qtbot.waitSignal(loader.loaded, timeout=WAIT_MS):
            loader.request(path, 32)
    assert loader.cached(paths[0], 32) is None
    assert loader.cached(paths[1], 32) is not None and loader.cached(paths[2], 32) is not None
    with pytest.raises(ValueError):
        ImageLoader(capacity=0)


def test_errors_are_reported_and_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0 not a picture")
    text = tmp_path / "notes.txt"
    text.write_text("hi", encoding="utf-8")
    loader = ImageLoader()
    for path in (broken, text):
        with qtbot.waitSignal(loader.failed, timeout=WAIT_MS) as got:
            loader.request(path, 64)
        assert got.args[1] and loader.error(path, 64) == got.args[1]
    with qtbot.assertNotEmitted(loader.failed, wait=100):
        loader.request(broken, 64)
    loader.forget()
    assert loader.error(broken, 64) is None
