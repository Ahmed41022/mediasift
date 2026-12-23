"""Time the window on a large library: how soon a page shows its rows, and whether it stalls.

Run from the repository root, on a library that ``bench_library`` made (it starts this as its
last steps) or on a copy of one:

    python -m benchmarks.bench_window --library <folder>

The real ``MainWindow`` runs offscreen, with its real worker thread. For each page:

- ``rows``: seconds from choosing the page until its first rows were painted;
- ``settled``: until everything it asked the library for was answered (the counts, the line of
  what is decided, the details of the files of the first group);
- ``stall``: the longest time, in milliseconds, in which the window's thread did not come back
  to its event loop. Pressing a key then does nothing. A timer that should tick every few
  milliseconds measures it, so time lost to the worker thread counts too, as it does for people.

Pictures cannot be shown as there are no files; the time to decode them is not part of this.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer
from PySide6.QtWidgets import QWidget

from benchmarks.bench_library import give_up_after
from benchmarks.made_library import LIBRARY_FOLDER
from benchmarks.memory import MemoryProbe
from mediasift.api import KINDS
from mediasift.gui import sound
from mediasift.gui.app import application
from mediasift.gui.images import collecting_on_this_thread, wait_for_pictures
from mediasift.gui.main_window import HISTORY, ORGANIZE, OVERVIEW, RULES, TAGS, MainWindow
from mediasift.gui.main_window import use_language as use_window_language
from mediasift.gui.review import ReviewPage
from mediasift.gui.worker import LibraryWorker

TICK_MS = 5
PATIENCE = 900.0
"""Seconds after which it is given up (``--patience``)."""
SCROLL_PATIENCE = 60.0


class Heart(QObject):
    """Ticks on the window's thread; the longest pause between two ticks is the stall."""

    def __init__(self) -> None:
        super().__init__()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._last = time.perf_counter()
        self._longest = 0.0
        self._timer.start(TICK_MS)

    def _tick(self) -> None:
        now = time.perf_counter()
        self._longest = max(self._longest, now - self._last)
        self._last = now

    def restart(self) -> None:
        self._last, self._longest = time.perf_counter(), 0.0

    def stall_ms(self) -> int:
        self._tick()
        return max(0, round(self._longest * 1000) - TICK_MS)


class Painted(QObject):
    """Notes when a widget was painted for the first time after :meth:`ask`."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__()
        self.at: float | None = None
        self._asked = False
        self._widget = widget
        widget.installEventFilter(self)

    def ask(self) -> None:
        """What is to be seen is there: paint it, also when nothing in it has changed."""
        self._asked = True
        self._widget.update()

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        if self._asked and self.at is None and event.type() == QEvent.Type.Paint:
            QTimer.singleShot(0, self._note)  # after the painting
        return False

    def _note(self) -> None:
        if self.at is None:
            self.at = time.perf_counter()

    def stop(self) -> None:
        self._widget.removeEventFilter(self)


def wait_until(done: Callable[[], bool], patience: float = PATIENCE) -> bool:
    """Run the event loop until ``done()``; False when it took too long."""
    if done():
        return True
    loop = QEventLoop()
    ends = time.perf_counter() + patience
    look = QTimer()
    look.timeout.connect(lambda: loop.quit() if done() or time.perf_counter() > ends else None)
    look.start(1)
    loop.exec()
    look.stop()
    return done()


class Session:
    """The window on one library, and the measurements made with it."""

    def __init__(self, folder: Path) -> None:
        self.app = application(["bench"])
        use_window_language("en")
        self.heart = Heart()
        self.worker = LibraryWorker.for_path(folder)
        self.pages: dict[str, dict[str, Any]] = {}

    def _quiet(self) -> bool:
        """Nothing asked of the library is waiting for its answer."""
        return not self.worker._pending

    def measure(
        self, name: str, act: Callable[[], None], shown: QWidget, ready: Callable[[], bool]
    ) -> dict[str, Any]:
        """Do ``act``, wait until ``ready()`` and ``shown`` was painted, then until quiet."""
        painted = Painted(shown)
        self.heart.restart()
        started = time.perf_counter()
        act()
        wait_until(ready)
        painted.ask()
        in_time = wait_until(lambda: painted.at is not None, 60.0)
        rows = (painted.at or time.perf_counter()) - started
        wait_until(self._quiet)
        settled = time.perf_counter() - started
        painted.stop()
        found: dict[str, Any] = {
            "rows": round(rows, 3),
            "settled": round(settled, 3),
            "stall": self.heart.stall_ms(),
        }
        if not in_time:
            found["gave_up"] = True
        self.pages[name] = found
        return found

    def start(self) -> None:
        """From making the window to the numbers on the first page."""

        def act() -> None:
            self.window = MainWindow(self.worker)
            self.window.show()
            self.worker.start()

        self.heart.restart()
        started = time.perf_counter()
        act()
        overview = self.window.overview
        wait_until(lambda: overview.snapshot is not None and self._quiet())
        self.window.grab()
        seconds = round(time.perf_counter() - started, 3)
        self.pages["start"] = {"rows": seconds, "stall": self.heart.stall_ms()}

    def overview(self) -> None:
        page = self.window.overview

        def act() -> None:
            page.snapshot = None
            self.window.show_page(OVERVIEW)

        self.window.show_page(RULES)
        wait_until(self._quiet)
        self.measure("overview", act, page, lambda: page.snapshot is not None)

    def review(self, kind: str) -> None:
        page = self.window.reviews[kind]
        groups = page.groups

        def ready() -> bool:
            return groups.model.rowCount() > 0 or groups.empty.isVisible()

        shown = self.measure(kind, lambda: self.window.show_page(kind), groups, ready)
        shown["groups"] = 0 if groups._count is None else groups._count.groups
        if groups.model.rowCount():
            self._select_largest(kind, page)
            self._scroll(kind, page, shown["groups"])

    def _select_largest(self, kind: str, page: ReviewPage) -> None:
        """Select the largest group among the rows loaded, coming from another group."""
        model = page.groups.model
        rows = range(model.rowCount())
        sizes = [len(group.members) if (group := model.group_at(row)) else 0 for row in rows]
        largest = max(rows, key=sizes.__getitem__)
        if len(sizes) < 2:
            return
        page.groups._select_row(1 if largest == 0 else 0)
        wait_until(self._quiet)
        wait_for_pictures()
        group = model.group_at(largest)
        assert group is not None

        def ready() -> bool:
            return page.compare.group is not None and page.compare.group.id == group.id

        name = f"{kind}: largest"
        found = self.measure(
            name, lambda: page.groups._select_row(largest), page.compare.row, ready
        )
        found["files"] = len(group.members)

    def _scroll(self, kind: str, page: ReviewPage, groups: int) -> None:
        """Pull the scroll bar down again and again until half of the groups are loaded."""
        model, view = page.groups.model, page.groups.list
        self.heart.restart()
        started = time.perf_counter()
        first = model.rowCount()
        while model.rowCount() < groups // 2 and model.has_more:
            before = model.rowCount()
            view.scrollToBottom()
            if model.canFetchMore():
                model.fetchMore()
            if not wait_until(lambda n=before: model.rowCount() > n, 60.0):  # type: ignore[misc]
                break
            if time.perf_counter() - started > SCROLL_PATIENCE:
                break
        if model.rowCount() == first:
            return
        self.pages[f"{kind}: scroll"] = {
            "seconds": round(time.perf_counter() - started, 3),
            "stall": self.heart.stall_ms(),
            "loaded": model.rowCount(),
        }

    def history(self) -> None:
        page = self.window.history

        def act() -> None:
            page.sessions = ()
            self.window.show_page(HISTORY)

        ready = lambda: bool(page.sessions) or page.empty_label.isVisible()  # noqa: E731
        self.measure("history", act, page, ready)

    def organize(self) -> None:
        """The plan of every picture and video, then of the music."""
        self.window.show_page(ORGANIZE)
        page = self.window.organize
        for name, root, music in (("pictures", "Pictures", False), ("music", "Music", True)):
            page.music_radio.setChecked(music)
            target = next(
                root_info.path
                for root_info in self.window.overview.snapshot.stats.roots  # type: ignore[union-attr]
                if root_info.path.name == root
            )
            page.target_edit.setText(str(target / "Organized"))
            wait_until(self._quiet)
            wait_until(page.can_preview, 5.0)
            found = self.measure(
                f"organize: {name}",
                page.preview,
                page.table.viewport(),
                lambda: page.model.rowCount() > 0,
            )
            found["moves"] = 0 if page.plan is None else len(page.plan.moves)

    def tags(self) -> None:
        self.window.show_page(TAGS)
        page = self.window.tags
        wait_until(self._quiet)
        found = self.measure("tags", page.check, page, lambda: page.report.isVisible())
        found["fixes"] = page.model.rowCount()

    def rules(self) -> None:
        page = self.window.rules

        def act() -> None:
            page.loaded = None
            self.window.show_page(RULES)

        self.measure("rules", act, page, lambda: page.loaded is not None)

    def close(self) -> None:
        self.window.close()
        self.app.processEvents()


def run_window(folder: Path, only: str | None = None) -> dict[str, Any]:
    """Open every page of the window on the library in ``folder``."""
    sound.default_output = sound.SilentOutput  # nothing here may open a sound device
    probe = MemoryProbe()
    before = probe.peak()
    session = Session(folder)
    with collecting_on_this_thread():
        session.start()
        parts: dict[str, Callable[[], None]] = {
            "overview": session.overview,
            **{kind: lambda kind=kind: session.review(kind) for kind in KINDS},  # type: ignore[misc]
            "history": session.history,
            "organize": session.organize,
            "tags": session.tags,
            "rules": session.rules,
        }
        for name, part in parts.items():
            if only is None or name in only.split(","):
                part()
        session.close()
    slowest = max(page["rows"] for page in session.pages.values() if "rows" in page)
    return {
        "seconds": slowest,
        "stall": max(page["stall"] for page in session.pages.values()),
        "peak_bytes": probe.peak(),
        "baseline_bytes": before,
        "pages": session.pages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark the window on a large library.")
    parser.add_argument("--library", type=Path, required=True, help="folder of a made library")
    parser.add_argument("--only", help="only these pages, separated by commas")
    parser.add_argument("--patience", type=float, default=PATIENCE, help="seconds to wait at most")
    args = parser.parse_args(argv)
    give_up_after(args.patience, MemoryProbe())
    result = run_window(args.library / LIBRARY_FOLDER, args.only)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
