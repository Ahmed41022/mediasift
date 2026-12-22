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
from tests.gui.sound_support import FakeOutput
from tests.media.tree import Expected, build_tree

WAIT_MS = 20_000


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if here in Path(item.path).parents:
            item.add_marker(pytest.mark.gui)


@pytest.fixture(scope="package", autouse=True)
def garbage_collected_on_the_gui_thread() -> Iterator[None]:
    """No automatic garbage collection while the window tests run: only on this thread.

    A test's widgets are owned by Python and can end up in reference cycles once the test
    lets go of them. Collected on a decoding thread (which allocates enough to trigger the
    collector, while ffmpeg reads a video), such a widget is deleted there, outside the GUI
    thread: Python crashed on Linux. ``widgets_really_deleted`` collects after each test, on
    this thread; the window does the same (``images.collecting_on_this_thread``).
    """
    import gc

    was_enabled = gc.isenabled()
    gc.disable()
    yield
    if was_enabled:
        gc.enable()


@pytest.fixture(autouse=True)
def widgets_really_deleted() -> Iterator[None]:
    """After each test, delete the widgets it left for later, then collect the garbage.

    pytest-qt closes a test's widgets with ``deleteLater``, which only runs when deferred
    deletions are processed. Without this they lived on into the next test, half torn down:
    Python's garbage collector cleared their Python side while Qt still called into them,
    which crashed Python 3.13 on Linux three different ways. Autouse and independent of
    ``qtbot``, so it is set up first and torn down after pytest-qt's own teardown.
    """
    yield
    import gc

    from PySide6.QtCore import QCoreApplication, QEvent

    app = QCoreApplication.instance()
    if app is None:
        return
    for _ in range(3):
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        app.processEvents()
        gc.collect()


@pytest.fixture(autouse=True)
def no_sound_device(monkeypatch: pytest.MonkeyPatch) -> list[FakeOutput]:
    """No test can open a sound device, not even by mistake: what the window plays goes to a
    fake output, and the real functions of Windows cannot be reached. The outputs made."""
    from mediasift.gui import sound

    made: list[FakeOutput] = []

    def fake() -> FakeOutput:
        made.append(FakeOutput())
        return made[-1]

    def forbidden(*_: object) -> None:
        raise AssertionError("a test reached for a real sound device")

    monkeypatch.setattr(sound, "default_output", fake)
    monkeypatch.setattr(sound, "_load_winmm", forbidden)
    monkeypatch.setattr(sound, "_PROGRAMS", ())
    return made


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
