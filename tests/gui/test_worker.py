"""The thread that owns the library: order, results on the GUI thread, errors, cancel."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from pytestqt.qtbot import QtBot

from mediasift.api import JobCancelled, JobContext, Library, LibraryBusy, MediaSiftError, Progress
from mediasift.db.connection import Database
from mediasift.db.migrate import load_migrations
from mediasift.gui.overview import OverviewPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS


def test_work_runs_in_order_off_the_gui_thread(qtbot: QtBot, worker: LibraryWorker) -> None:
    gui_thread = threading.get_ident()
    ran: list[tuple[int, int]] = []
    delivered: list[tuple[Any, int]] = []

    def make(n: int) -> Any:
        def work(library: Library, _job: JobContext) -> int:
            ran.append((n, threading.get_ident()))
            return n * 10

        return work

    for n in range(5):
        worker.submit(
            f"job {n}",
            make(n),
            on_done=lambda r: delivered.append((r, threading.get_ident())),
            quiet=True,
        )
    qtbot.waitUntil(lambda: len(delivered) == 5, timeout=WAIT_MS)
    assert [n for n, _ in ran] == [0, 1, 2, 3, 4]
    assert all(ident != gui_thread for _, ident in ran)
    assert delivered == [(n * 10, gui_thread) for n in range(5)]


def test_the_library_is_usable_from_work(qtbot: QtBot, worker: LibraryWorker) -> None:
    got: list[Any] = []
    worker.submit("stats", lambda library, _job: library.stats(), on_done=got.append, quiet=True)
    qtbot.waitUntil(lambda: bool(got), timeout=WAIT_MS)
    assert got[0].groups == 5
    assert worker.directory is not None and worker.directory == got[0].directory


def test_errors_go_to_on_error_or_the_failed_signal(qtbot: QtBot, worker: LibraryWorker) -> None:
    errors: list[BaseException] = []

    def boom(_library: Library, _job: JobContext) -> None:
        raise MediaSiftError("no luck")

    worker.submit("first", boom, on_error=errors.append)
    qtbot.waitUntil(lambda: bool(errors), timeout=WAIT_MS)
    assert str(errors[0]) == "no luck"
    with qtbot.waitSignal(worker.failed, timeout=WAIT_MS) as failed:
        worker.submit("second", boom)
    assert failed.args[0] == "second" and str(failed.args[1]) == "no luck"


def test_jobs_report_progress_and_busy(qtbot: QtBot, worker: LibraryWorker) -> None:
    seen: list[Progress] = []
    worker.job_progress.connect(lambda _id, p: seen.append(p))
    busy: list[bool] = []
    worker.busy_changed.connect(busy.append)

    def work(_library: Library, job: JobContext) -> None:
        with job.stage("counting", total=3) as stage:
            for _ in range(3):
                stage.advance()

    with qtbot.waitSignals(
        [worker.job_started, worker.job_finished, worker.changed], timeout=WAIT_MS
    ):
        worker.submit("count", work)
    assert busy == [True, False]
    assert seen and seen[0].stage == "counting" and seen[-1].total == 3
    assert not worker.busy


def test_cancel_stops_a_running_job(qtbot: QtBot, worker: LibraryWorker) -> None:
    started = threading.Event()

    def slow(_library: Library, job: JobContext) -> None:
        started.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job.raise_if_cancelled()
            time.sleep(0.01)

    finished: list[object] = []
    worker.job_finished.connect(lambda _id, error: finished.append(error))
    changed: list[bool] = []
    worker.changed.connect(lambda: changed.append(True))
    worker.submit("slow", slow)
    assert started.wait(WAIT_MS / 1000)
    worker.cancel()
    qtbot.waitUntil(lambda: bool(finished), timeout=WAIT_MS)
    assert isinstance(finished[0], JobCancelled)
    assert not changed  # a cancelled job changed nothing worth reloading


def test_queued_work_cancelled_before_it_starts(qtbot: QtBot, worker: LibraryWorker) -> None:
    gate = threading.Event()
    errors: list[BaseException] = []
    worker.submit("hold", lambda _l, _j: gate.wait(WAIT_MS / 1000))
    later = worker.submit("later", lambda _l, _j: None, on_error=errors.append)
    worker.cancel(later)
    gate.set()
    qtbot.waitUntil(lambda: bool(errors), timeout=WAIT_MS)
    assert isinstance(errors[0], JobCancelled)


def test_a_busy_library_fails_to_open(qtbot: QtBot, library_dir: Path) -> None:
    with Library.open(library_dir):
        made = LibraryWorker.for_path(library_dir)
        with qtbot.waitSignal(made.open_failed, timeout=WAIT_MS) as failed:
            made.start()
        assert isinstance(failed.args[0], LibraryBusy)
        errors: list[BaseException] = []
        made.submit("never", lambda _l, _j: None, on_error=errors.append)
        qtbot.waitUntil(lambda: bool(errors), timeout=WAIT_MS)
        assert isinstance(errors[0], JobCancelled)
        assert made.close()


def test_close_releases_the_library(qtbot: QtBot, library_dir: Path) -> None:
    made = LibraryWorker.for_path(library_dir)
    with qtbot.waitSignal(made.opened, timeout=WAIT_MS):
        made.start()
    assert made.close()
    Library.open(library_dir).close()  # the writer lock is free again


def test_results_after_close_or_for_deleted_widgets_are_dropped(
    qtbot: QtBot, library_dir: Path
) -> None:
    from PySide6.QtWidgets import QLabel

    made = LibraryWorker.for_path(library_dir)
    with qtbot.waitSignal(made.opened, timeout=WAIT_MS):
        made.start()
    label = QLabel()
    gate = threading.Event()
    made.submit("hold", lambda _l, _j: gate.wait(WAIT_MS / 1000), quiet=True)
    made.submit("text", lambda _l, _j: "late", on_done=label.setText, quiet=True)
    import shiboken6

    shiboken6.delete(label)
    got: list[object] = []
    made.submit("after", lambda _l, _j: 1, on_done=got.append, quiet=True)
    gate.set()
    qtbot.waitUntil(lambda: bool(got), timeout=WAIT_MS)  # the deleted label was skipped
    made.submit("closed", lambda _l, _j: 2, on_done=got.append, quiet=True)
    assert made.close()
    qtbot.wait(100)
    assert got == [1]


def test_results_for_deleted_widgets_are_dropped_through_partial(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    """Pages pass ``partial(self.method, generation)``: it must be checked like the method."""
    from functools import partial

    import shiboken6
    from PySide6.QtWidgets import QLabel

    class Page(QLabel):
        def answer(self, generation: int, result: object) -> None:
            self.setText(f"{generation}: {result}")

    gate = threading.Event()
    page = Page()
    got: list[object] = []
    worker.submit("hold", lambda _l, _j: gate.wait(WAIT_MS / 1000), quiet=True)
    worker.submit("late", lambda _l, _j: "late", on_done=partial(page.answer, 1), quiet=True)
    worker.submit("after", lambda _l, _j: 1, on_done=got.append, quiet=True)
    shiboken6.delete(page)
    gate.set()
    qtbot.waitUntil(lambda: bool(got), timeout=WAIT_MS)  # no error from the deleted page


def test_an_answer_to_a_half_deleted_page_is_dropped(qtbot: QtBot, worker: LibraryWorker) -> None:
    """A page whose child Qt already deleted: the answer is dropped, other errors are not."""
    import shiboken6
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    class Page(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.label = QLabel(self)
            QVBoxLayout(self).addWidget(self.label)

        def answer(self, result: object) -> None:
            self.label.setText(str(result))

    page = Page()
    qtbot.addWidget(page)
    shiboken6.delete(page.label)  # the page lives on, its child is gone
    got: list[object] = []
    worker.submit("late", lambda _l, _j: "late", on_done=page.answer, quiet=True)
    worker.submit("after", lambda _l, _j: 1, on_done=got.append, quiet=True)
    qtbot.waitUntil(lambda: bool(got), timeout=WAIT_MS)  # no error reached the event loop

    def broken(_result: object) -> None:
        raise RuntimeError("a real bug")

    with qtbot.captureExceptions() as caught:
        worker.submit("bug", lambda _l, _j: 1, on_done=broken, quiet=True)
        qtbot.waitUntil(lambda: bool(caught), timeout=WAIT_MS)
    assert "a real bug" in str(caught[0][1])


def test_the_window_says_that_an_older_library_is_upgraded(qtbot: QtBot, tmp_path: Path) -> None:
    folder = tmp_path / "older"
    Database.open(folder, migrations=load_migrations()[:-1]).close()
    made = LibraryWorker.for_path(folder)
    page = OverviewPage(made)
    qtbot.addWidget(page)
    with qtbot.waitSignals([made.upgrading, made.opened], timeout=WAIT_MS, order="strict"):
        made.start()
    try:
        assert page.files_label.text().startswith("Upgrading the library")
        page.refresh()
        qtbot.waitUntil(lambda: page.files_label.text().startswith("0 files"), timeout=WAIT_MS)
    finally:
        assert made.close()
