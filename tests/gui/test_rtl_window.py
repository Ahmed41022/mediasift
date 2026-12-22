"""The window in Arabic: right to left, no English left over, and switching back and forth."""

from __future__ import annotations

import types
from collections.abc import Iterator
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from pytestqt.qtbot import QtBot

from mediasift.api import EXACT, ExitCode, Library, Progress
from mediasift.gui import app as app_module
from mediasift.gui import i18n
from mediasift.gui.common import SHOWN_KINDS
from mediasift.gui.i18n import ar, tr
from mediasift.gui.jobs import JobPanel
from mediasift.gui.main_window import HISTORY, MainWindow, use_language
from mediasift.gui.organize.text import TEMPLATE_FIELDS
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.rtl_support import latin_left, window_texts
from tests.media.tree import Expected

RTL, LTR = Qt.LayoutDirection.RightToLeft, Qt.LayoutDirection.LeftToRight


@pytest.fixture
def arabic(qtbot: QtBot) -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.fixture
def back_to_english(qtbot: QtBot) -> Iterator[None]:
    yield
    use_language(i18n.ENGLISH)


def _open_window(qtbot: QtBot, worker: LibraryWorker) -> MainWindow:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.show()
    window.refresh()
    qtbot.waitUntil(lambda: window.overview.snapshot is not None, timeout=WAIT_MS)
    return window


def _load_every_page(qtbot: QtBot, window: MainWindow) -> None:
    """Show each page until what it reads is in: groups, the compared files, the history."""
    for kind in SHOWN_KINDS:
        window.show_page(kind)
        review = window.reviews[kind]
        qtbot.waitUntil(
            lambda r=review: r.tally is not None and r.groups.header.text() != tr("Reading groups"),
            timeout=WAIT_MS,
        )
    exact = window.reviews[EXACT]
    qtbot.waitUntil(
        lambda: len(exact.compare.details) == len(exact.compare.panes) > 0, timeout=WAIT_MS
    )
    with qtbot.waitSignal(window.history.refreshed, timeout=WAIT_MS):
        window.show_page(HISTORY)


def _paths_of(tree: Expected, library_dir: Path) -> set[str]:
    """Paths, folder names and file names the window may show as they are."""
    found = {str(library_dir), str(library_dir.resolve()), str(tree.root), str(tree.root.resolve())}
    for path in tree.root.rglob("*"):
        found.update((str(path), str(path.resolve()), path.name))
    return found


def _pages(window: MainWindow) -> list[QWidget]:
    return [
        window.overview,
        *window.reviews.values(),
        window.organize,
        window.history,
        window.jobs,
        window.nav,
    ]


@pytest.mark.usefixtures("arabic")
def test_the_arabic_window_is_right_to_left_and_has_no_english_left(
    qtbot: QtBot, worker: LibraryWorker, tree: Expected, library_dir: Path
) -> None:
    window = _open_window(qtbot, worker)
    _load_every_page(qtbot, window)

    assert QApplication.layoutDirection() == RTL and window.layoutDirection() == RTL
    assert all(page.isRightToLeft() for page in _pages(window))
    texts = window_texts(window)
    # The walk reached the menu, the page list, the group list, the compare table, the
    # hidden apply panel and the history table, in Arabic.
    everything = "\n".join(texts)
    for english in (
        "Language",
        "Overview",
        "Nothing decided yet",
        "Size",
        "Apply decisions",
        "Session",
        "Exact duplicates",
        "Organize",
        "Preview",
        "Date from",
    ):
        assert ar.CATALOG[english] in everything, english
    allowed = _paths_of(tree, library_dir) | {TEMPLATE_FIELDS}  # field names are code, not prose
    language_names = {i18n.language_name(code) for code in i18n.languages()}
    english = {
        text: left
        for text in texts
        if text not in language_names and (left := latin_left(text, allowed))
    }
    assert not english


def test_latin_left_tells_an_english_sentence_from_names_keys_and_sizes() -> None:
    allowed = {r"C:\photos\My Holiday ✈ 2020.jpg", "IMG_0001 copy.JPG"}
    assert latin_left("الحجم: \u20681.5 MiB\u2069، 812 B") == ""
    assert latin_left(ar.CATALOG["Take back the last decision (Ctrl+Z)"]) == ""
    assert latin_left("MediaSift — \u2068C:\\photos\\My Holiday ✈ 2020.jpg\u2069", allowed) == ""
    assert latin_left("IMG_0001 copy.JPG", allowed) == ""
    assert latin_left("تعذّر فتح المكتبة: file is busy") == "file is busy"
    assert latin_left("Ready") == "Ready"
    assert latin_left("a.jpg") == "a jpg"  # a file name the test did not name is English


def test_switching_the_language_rebuilds_the_pages_on_the_same_worker(
    qtbot: QtBot, worker: LibraryWorker, back_to_english: None
) -> None:
    window = _open_window(qtbot, worker)
    window.show_page(EXACT)
    old_overview = window.overview
    assert window.nav.item(0).text() == "Overview" and window.layoutDirection() == LTR

    window.set_language(i18n.ARABIC)  # while the exact page is still reading its groups
    assert window.worker is worker and window.current_page == EXACT
    assert window.nav.item(0).text() == ar.CATALOG["Overview"]
    assert window.language_menu.title() == ar.CATALOG["Language"]
    assert window.language_actions[i18n.ARABIC].isChecked()
    assert window.layoutDirection() == RTL and all(p.isRightToLeft() for p in _pages(window))
    groups = window.reviews[EXACT].groups
    qtbot.waitUntil(lambda: groups.model.rowCount() == 5, timeout=WAIT_MS)
    assert ar.CATALOG["Nothing decided yet"] in groups.model.index(0).data()
    # The old pages go once the worker has answered all they asked for.
    qtbot.waitUntil(lambda: window.retired_pages == 0, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: not shiboken6.isValid(old_overview), timeout=WAIT_MS)

    window.language_actions[i18n.ENGLISH].trigger()  # the menu, as a person would
    assert i18n.language() == i18n.ENGLISH and window.layoutDirection() == LTR
    assert not any(p.isRightToLeft() for p in _pages(window))
    assert window.nav.item(0).text() == "Overview" and window.current_page == EXACT
    qtbot.waitUntil(lambda: window.retired_pages == 0, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: window.overview.snapshot is not None, timeout=WAIT_MS)


@pytest.mark.usefixtures("arabic")
def test_the_job_panel_names_the_stage_in_arabic(qtbot: QtBot, tmp_path: Path) -> None:
    worker = LibraryWorker.for_path(tmp_path / "never-opened")
    panel = JobPanel(worker)
    qtbot.addWidget(panel)
    worker.job_started.emit(1, tr("Scanning"))
    worker.job_progress.emit(1, Progress("scan", done=3, total=10))
    text = panel.detail.text()
    assert ar.CATALOG["Looking through the folders"] in text and not latin_left(text)


@pytest.mark.usefixtures("arabic")
def test_isolates_are_invisible_and_take_no_room(qtbot: QtBot) -> None:
    label = QLabel()
    qtbot.addWidget(label)
    metrics = QFontMetrics(label.font())
    path = "/home/sara/2024/a.jpg"
    width = metrics.horizontalAdvance(path)
    assert metrics.horizontalAdvance(i18n.isolate(path)) == width
    assert metrics.horizontalAdvance(i18n.isolate_in_rtl(path)) == width


def test_the_window_opens_in_the_system_language(
    qtbot: QtBot, library_dir: Path, monkeypatch: pytest.MonkeyPatch, back_to_english: None
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(app_module.QMessageBox, "critical", lambda _p, _t, text: shown.append(text))
    monkeypatch.setattr(app_module, "system_language", lambda: i18n.ARABIC)
    with Library.open(library_dir):  # busy: the window opens, says why, and closes
        assert app_module.run(library_dir) == ExitCode.BUSY
        assert i18n.language() == i18n.ARABIC and QApplication.layoutDirection() == RTL
        assert shown and shown[0].startswith(
            ar.CATALOG["The library cannot be opened: {reason}"][:12]
        )

        assert app_module.run(library_dir, language=i18n.ENGLISH) == ExitCode.BUSY
        assert i18n.language() == i18n.ENGLISH and QApplication.layoutDirection() == LTR
        assert shown[1].startswith("The library cannot be opened")


class _Locale:
    def __init__(self, ui: list[str], name: str) -> None:
        self._ui, self._name = ui, name

    def uiLanguages(self) -> list[str]:
        return self._ui

    def name(self) -> str:
        return self._name


@pytest.mark.parametrize(
    ("ui", "name", "expected"),
    [(["ar-EG", "en-US"], "en_US", "ar"), (["en-GB"], "ar_EG", "en"), ([], "ar_SA", "ar")],
)
def test_the_system_language_is_the_interface_language(
    monkeypatch: pytest.MonkeyPatch, ui: list[str], name: str, expected: str
) -> None:
    locale = _Locale(ui, name)
    monkeypatch.setattr(app_module, "QLocale", types.SimpleNamespace(system=lambda: locale))
    assert app_module.system_language() == expected
