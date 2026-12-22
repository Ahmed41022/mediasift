"""The window shell, offscreen: overview, pages, jobs, cancel, errors."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from mediasift.api import EXACT, ExitCode, Library
from mediasift.gui import app as app_module
from mediasift.gui.common import SHOWN_KINDS
from mediasift.gui.main_window import HISTORY, OVERVIEW, MainWindow
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS


@pytest.fixture
def window(qtbot: QtBot, worker: LibraryWorker) -> Iterator[MainWindow]:
    made = MainWindow(worker)
    qtbot.addWidget(made)
    made.show()
    made.refresh()
    qtbot.waitUntil(lambda: made.overview.snapshot is not None, timeout=WAIT_MS)
    yield made


def test_overview_shows_the_library(window: MainWindow) -> None:
    overview = window.overview
    assert "5 groups" in overview.kind_labels[EXACT].text()
    assert overview.kind_labels[SHOWN_KINDS[1]].text() == "not searched yet"
    assert "files" in overview.files_label.text()
    assert "media" in overview.roots_label.text()
    assert window.jobs.title.text() == "Ready" and not window.jobs.cancel_button.isEnabled()


def test_every_page_opens_and_loads(qtbot: QtBot, window: MainWindow) -> None:
    for key in (EXACT, *SHOWN_KINDS[1:], HISTORY, OVERVIEW):
        window.show_page(key)
        assert window.current_page == key
    window.show_page(EXACT)
    groups = window.reviews[EXACT].groups
    qtbot.waitUntil(lambda: groups.model.rowCount() == 5, timeout=WAIT_MS)
    compare = window.reviews[EXACT].compare
    assert compare.group is not None and compare.group.id == groups.model.group_at(0).id


def test_a_job_from_the_overview_runs_and_refreshes(qtbot: QtBot, window: MainWindow) -> None:
    with qtbot.waitSignal(window.worker.changed, timeout=WAIT_MS):
        qtbot.mouseClick(window.overview.buttons["similar"], Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: window.overview.kind_labels[SHOWN_KINDS[1]].text() != "not searched yet",
        timeout=WAIT_MS,
    )
    assert window.jobs.title.text() == "Ready"
    assert window.jobs.detail.text() == "Finished."


def test_add_a_folder_then_scan(qtbot: QtBot, window: MainWindow, tmp_path: Path) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "notes.bin").write_bytes(b"x" * 5000)
    window.overview.choose_folder = lambda _parent: str(extra)
    with qtbot.waitSignal(window.worker.changed, timeout=WAIT_MS):
        window.overview.buttons["add"].click()
    qtbot.waitUntil(lambda: "extra" in window.overview.roots_label.text(), timeout=WAIT_MS)
    with qtbot.waitSignal(window.worker.changed, timeout=WAIT_MS):
        window.overview.buttons["scan"].click()


def test_choosing_no_folder_does_nothing(window: MainWindow) -> None:
    window.overview.choose_folder = lambda _parent: None
    window.overview.buttons["add"].click()
    assert not window.worker.busy


def test_a_failed_job_shows_a_banner(qtbot: QtBot, window: MainWindow, tmp_path: Path) -> None:
    window.overview.choose_folder = lambda _parent: str(tmp_path / "does-not-exist")
    window.overview.buttons["add"].click()
    qtbot.waitUntil(window.banner.isVisible, timeout=WAIT_MS)
    assert "Adding" in window.banner.text.text()
    window.banner.findChild(type(window.overview.buttons["add"]), "errorClose").click()
    assert not window.banner.isVisible()


def test_cancel_from_the_job_panel(qtbot: QtBot, window: MainWindow) -> None:
    import threading
    import time

    from mediasift.api import JobCancelled, JobContext

    started = threading.Event()

    def slow(_library: Library, job: JobContext) -> None:
        started.set()
        while True:
            job.raise_if_cancelled()
            time.sleep(0.01)

    finished: list[object] = []
    window.worker.job_finished.connect(lambda _id, error: finished.append(error))
    window.worker.submit("Slow job", slow)
    qtbot.waitUntil(lambda: window.jobs.cancel_button.isEnabled(), timeout=WAIT_MS)
    assert window.jobs.title.text() == "Slow job"
    window.jobs.cancel_button.click()
    qtbot.waitUntil(lambda: bool(finished), timeout=WAIT_MS)
    assert isinstance(finished[0], JobCancelled)
    assert window.jobs.detail.text() == "Stopped."
    assert not window.banner.isVisible()  # stopping is not an error


def test_a_busy_library_disables_the_jobs(qtbot: QtBot, library_dir: Path) -> None:
    with Library.open(library_dir):
        made = LibraryWorker.for_path(library_dir)
        window = MainWindow(made)
        qtbot.addWidget(window)
        window.show()
        with qtbot.waitSignal(made.open_failed, timeout=WAIT_MS):
            made.start()
        assert window.banner.isVisible() and "cannot be opened" in window.banner.text.text()
        assert not any(b.isEnabled() for b in window.overview.buttons.values())
        assert made.close()


def test_run_returns_the_busy_exit_code(
    qtbot: QtBot, library_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(
        app_module.QMessageBox, "critical", lambda _parent, _title, text: shown.append(text)
    )
    with Library.open(library_dir):
        code = app_module.run(library_dir)
    assert code == ExitCode.BUSY and shown


def test_closing_the_window_closes_the_library(qtbot: QtBot, library_dir: Path) -> None:
    made = LibraryWorker.for_path(library_dir)
    window = MainWindow(made)
    qtbot.addWidget(window)
    with qtbot.waitSignal(made.opened, timeout=WAIT_MS):
        made.start()
    window.close()
    Library.open(library_dir).close()


def test_the_command_line_does_not_load_qt() -> None:
    code = (
        "import sys, mediasift.cli.main; print(any(m.startswith('PySide6') for m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
