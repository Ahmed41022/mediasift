"""Shared helpers of the review tests: workers, pages, keys, snapshots of the media tree."""

from __future__ import annotations

import contextlib
import hashlib
import io
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEventLoop, Qt, QTimer
from pytestqt.qtbot import QtBot

from mediasift.api import GroupInfo, JobContext, Library
from mediasift.gui.groups import GroupsPage
from mediasift.gui.review import ReviewPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.media.images import build_exif, save_jpeg, scene


def _warm_up_rawpy() -> None:
    """Use rawpy once here, in the main thread.

    The first use of rawpy from several picture threads at once (the compare view decodes every
    picture of a group together, and the test tree has junk .nef files) can crash the
    interpreter inside the library's lazy start-up. Once started here, they only find it.
    """
    with contextlib.suppress(Exception):
        import rawpy

        rawpy.imread(io.BytesIO(b"not a raw file"))


_warm_up_rawpy()

QUARANTINE = "quarantine"  # part of the name of the folder removed files go to

Snapshot = dict[str, tuple[str, int]]


def snapshot(root: Path, *, with_quarantine: bool = False) -> Snapshot:
    """Relative path, sha256 and mtime of every file under ``root``.

    The quarantine folder lives inside a library folder; it is left out unless asked for.
    """
    found: Snapshot = {}
    for path in sorted(root.rglob("*")):
        if not with_quarantine and QUARANTINE in path.relative_to(root).parts[0]:
            continue
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            found[path.relative_to(root).as_posix()] = (digest, path.stat().st_mtime_ns)
    return found


def contents(root: Path) -> Counter[str]:
    """Every file's hash under ``root``: what must never be lost."""
    return Counter(
        hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()
    )


def open_worker(folder: Path) -> LibraryWorker:
    """A started worker on ``folder``, opened before this returns (a local event loop)."""
    made = LibraryWorker.for_path(folder)
    loop = QEventLoop()
    made.opened.connect(loop.quit)
    made.open_failed.connect(loop.quit)
    QTimer.singleShot(WAIT_MS, loop.quit)
    made.start()
    loop.exec()
    assert made.directory is not None, "the library did not open"
    return made


def ask(qtbot: QtBot, worker: LibraryWorker, work: Callable[[Library], Any]) -> Any:
    """Run ``work(library)`` on the worker and wait for its result: reads through the API."""
    box: list[Any] = []

    def run(library: Library, _job: JobContext) -> Any:
        return work(library)

    worker.submit("test read", run, on_done=box.append, quiet=True)
    qtbot.waitUntil(lambda: bool(box), timeout=WAIT_MS)
    return box[0]


def stored(qtbot: QtBot, worker: LibraryWorker, group_id: int) -> GroupInfo:
    group = ask(qtbot, worker, lambda library: library.group(group_id))
    assert isinstance(group, GroupInfo)
    return group


def decisions(group: GroupInfo) -> dict[str, tuple[str | None, str | None]]:
    """Decision and who made it, by file name."""
    return {m.path.name: (m.decision, m.decided_by) for m in group.members}


def make_page(
    qtbot: QtBot,
    worker: LibraryWorker,
    kind: str = "exact",
    page_size: int | None = None,
    list_height: int | None = None,
) -> ReviewPage:
    """A shown review page with its first group selected and its summary read."""
    groups = None if page_size is None else GroupsPage(worker, kind, page_size=page_size)
    page = ReviewPage(worker, kind, groups=groups)
    qtbot.addWidget(page)
    page.resize(1200, 700)
    if list_height is not None:  # a list too short to show a second page: it is not fetched
        page.groups.list.setMaximumHeight(list_height)
    page.show()
    page.refresh()
    qtbot.waitUntil(
        lambda: page.compare.group is not None and page.tally is not None, timeout=WAIT_MS
    )
    return page


def press(
    qtbot: QtBot,
    page: ReviewPage,
    key: Qt.Key,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    *,
    wait: bool = True,
) -> None:
    """Press a key with the focus on the group list, and wait until the decision is answered."""
    page.groups.list.setFocus()
    qtbot.keyClick(page.groups.list, key, modifiers)
    if wait:
        qtbot.waitUntil(lambda: page.idle, timeout=WAIT_MS)


def current_names(page: ReviewPage) -> list[str]:
    return [m.path.name for m in page.compare.members()]


def build_pictures(base: Path, *, bursts: bool) -> Path:
    """A library of three near-identical pictures taken seconds apart (a burst, and also a
    group of similar pictures) and one other picture. Returns the library folder."""
    media = base / "media"
    for number in range(3):
        taken = datetime(2024, 5, 1, 10, 0, number)
        save_jpeg(
            scene(7, (400, 300)),
            media / f"shot{number}.jpg",
            quality=90 - 10 * number,
            exif=build_exif(taken=taken, make="Canon", model="R5"),
        )
    save_jpeg(scene(21, (400, 300)), media / "other.jpg", quality=85)
    folder = base / "lib"
    with Library.open(folder) as library:
        library.add_root(media)
        library.scan()
        if bursts:
            library.find_bursts()
        else:
            library.find_similar()
    return folder
