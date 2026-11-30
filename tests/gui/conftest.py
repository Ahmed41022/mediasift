"""Window tests run offscreen and are skipped when PySide6 is not installed."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6", reason="the window needs PySide6: pip install -e '.[gui]'")

from mediasift.api import Library
from mediasift.gui import i18n
from mediasift.gui.worker import LibraryWorker
from tests.media.tree import Expected, build_tree

WAIT_MS = 20_000


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if here in Path(item.path).parents:
            item.add_marker(pytest.mark.gui)


@pytest.fixture(autouse=True)
def english() -> Iterator[None]:
    i18n.set_language(i18n.ENGLISH)
    yield
    i18n.set_language(i18n.ENGLISH)


@pytest.fixture
def tree(tmp_path: Path) -> Expected:
    return build_tree(tmp_path / "media")


@pytest.fixture
def library_dir(tmp_path: Path, tree: Expected) -> Path:
    """A closed library with the test tree scanned and its exact duplicates found."""
    folder = tmp_path / "lib"
    with Library.open(folder) as library:
        library.add_root(tree.root)
        library.scan()
        library.find_exact()
    return folder


@pytest.fixture
def worker(qtbot: object, library_dir: Path) -> Iterator[LibraryWorker]:
    """A started worker on ``library_dir``; closed after the test."""
    from pytestqt.qtbot import QtBot

    assert isinstance(qtbot, QtBot)
    made = LibraryWorker.for_path(library_dir)
    with qtbot.waitSignal(made.opened, timeout=WAIT_MS):
        made.start()
    yield made
    assert made.close()
