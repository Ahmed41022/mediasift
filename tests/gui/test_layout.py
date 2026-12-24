"""The window fits a small laptop: every page, in every language, at 1000 x 560.

Too high a page is scrolled; nothing may reach past the side of the window, and nothing may be
squeezed below what it needs. Measured with a font a little larger than Windows' own, so that
a wider font of another system still fits.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QWidget,
)
from pytestqt.qtbot import QtBot

from mediasift.api import EXACT, KINDS, Library, Progress
from mediasift.gui import groups as groups_module
from mediasift.gui import i18n
from mediasift.gui.flow import FlowLayout, WrapLabel, breakable
from mediasift.gui.i18n import tr
from mediasift.gui.main_window import (
    ORGANIZE,
    PHONE,
    TAGS,
    MainWindow,
    opening_place,
    use_language,
)
from mediasift.gui.phone import network
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import open_worker
from tests.media.images import save_jpeg, scene, similar_scene
from tests.media.tree import build_tree

SMALL = QSize(1000, 560)
LONG_FOLDER = "Holiday_photos_of_the_summer_with_the_whole_family_by_the_sea_and_more"
LONG_NAME = "IMG_20230715_edited_final_copy_of_the_original_picture_{}.jpg"


@pytest.fixture
def real_font(qtbot: QtBot) -> Iterator[None]:
    """Text of a real size: offscreen Qt on Windows would otherwise draw every letter as a
    box twice as wide."""
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    before = app.font()
    font = QFont(before)
    if sys.platform == "win32":
        folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for name in ("segoeui.ttf", "segoeuib.ttf"):
            QFontDatabase.addApplicationFont(str(folder / name))
        font.setFamily("Segoe UI")
    font.setPixelSize(14)  # Windows' 9 point is 12 pixels
    app.setFont(font)
    yield
    app.setFont(before)


@pytest.fixture
def busy_library(tmp_path: Path) -> Path:
    """A library with groups, in a folder and with files whose names have no place to wrap."""
    media = tmp_path / "media" / LONG_FOLDER
    build_tree(media)
    for number in range(2):
        picture = scene(40) if number == 0 else similar_scene(40, shift=3)
        path = media / "pictures" / LONG_NAME.format(number)
        path.parent.mkdir(exist_ok=True)
        save_jpeg(picture, path)
    folder = tmp_path / "library"
    with Library.open(folder) as library:
        library.add_root(tmp_path / "media")
        library.scan()
        library.find_exact()
        library.find_similar()
        for kind in KINDS[:2]:
            library.suggest(kind)
    return folder


@pytest.fixture
def busy_worker(busy_library: Path) -> Iterator[LibraryWorker]:
    made = open_worker(busy_library)
    yield made
    assert made.close()


def too_wide(window: MainWindow) -> list[str]:
    """What of the page in front does not fit its width."""
    page = window.pages[window.current_page]
    problems = []
    if window.size() != SMALL:
        problems.append(f"window {window.width()}x{window.height()}")
    if window.scroller.horizontalScrollBar().maximum() > 0:
        problems.append(f"the page needs {page.minimumSizeHint().width()} pixels")
    for area in page.findChildren(QScrollArea):
        # the files of a group stand side by side: of more than two, some are scrolled to
        of_files = area.objectName() == "compareScroll"
        if area.isVisible() and not of_files and area.horizontalScrollBar().maximum() > 0:
            problems.append(f"{area.objectName()} scrolls sideways")
    for area in page.findChildren(QScrollArea):
        if area.isVisible() and area.objectName() == "compareScroll":
            needed = area.widget().minimumSizeHint().height()
            if area.widget().height() < needed:
                problems.append(f"the panes are cut off: {area.widget().height()} of {needed}")
    for widget in page.findChildren(QWidget):
        if not widget.isVisible() or _inside_scrolled(widget, page):
            continue
        parent = widget.parentWidget()
        assert parent is not None
        name = f"{type(widget).__name__} {widget.objectName()}"
        if widget.geometry().left() < 0 or widget.geometry().right() > parent.width():
            problems.append(f"{name} reaches past the side of its place")
        ignored = widget.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored
        if not ignored and widget.width() < widget.minimumSizeHint().width():
            problems.append(f"{name} is cut: {widget.width()}")
    return problems


def _inside_scrolled(widget: QWidget, page: QWidget) -> bool:
    """True for what moves under a scroll bar, such as the rows of a table."""
    parent = widget.parentWidget()
    while parent is not None and parent is not page:
        if isinstance(parent, QAbstractScrollArea | QAbstractItemView):
            return True
        parent = parent.parentWidget()
    return False


def _settle(qtbot: QtBot, window: MainWindow) -> None:
    """Wait until the worker has answered, and the layouts after it."""
    qtbot.waitUntil(lambda: not window.worker.busy, timeout=WAIT_MS)
    done: list[object] = []
    window.worker.submit("", lambda _library, _job: None, on_done=done.append, quiet=True)
    qtbot.waitUntil(lambda: bool(done), timeout=WAIT_MS)
    qtbot.wait(30)


@pytest.mark.parametrize("language", i18n.languages())
def test_every_page_fits_a_window_of_1000_by_560(
    qtbot: QtBot,
    busy_worker: LibraryWorker,
    real_font: None,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
) -> None:
    use_language(language)
    window = MainWindow(busy_worker)
    qtbot.addWidget(window)
    window.phone.find_addresses = lambda: [network.Address("127.0.0.1", "Wi-Fi", network.WIFI)]
    window.show()
    window.resize(SMALL)
    problems: dict[str, list[str]] = {}

    def check(state: str) -> None:
        _settle(qtbot, window)
        if found := too_wide(window):
            problems[state] = found

    for key in window.pages:
        window.show_page(key)
        check(key)

    window.show_page(EXACT)
    review = window.reviews[EXACT]
    review.toggle_why()
    check("why")
    review.close_why()
    review.open_preview()
    check("apply")
    review.close_panel()
    window.show_page(ORGANIZE)
    window.organize.music_radio.setChecked(True)
    window.organize.target_edit.setText(str(busy_worker.directory))
    window.organize.preview()
    check("organize music")
    window.show_page(TAGS)
    window.tags.check_button.click()
    check("tags checked")
    window.show_page(PHONE)
    window.phone_page.turn_on()
    check("phone on")
    window.phone.turn_off()

    # a job at work, a message with a long path, and no ffmpeg
    window.show_page(EXACT)
    window.jobs._started(99, tr("Adding {folder}", folder=LONG_FOLDER))
    window.jobs._progress(99, Progress("video signatures", 1_234_567, 9_876_543))
    window.show_error(tr("The library cannot be opened: {reason}", reason=LONG_FOLDER * 3))
    check("job and message")
    monkeypatch.setattr(
        groups_module, "ffmpeg_problem", lambda: f"ffmpeg was not found at /{LONG_FOLDER}"
    )
    for key in ("similar_video", "similar_audio"):
        window.show_page(key)
        window.reviews[key].refresh()
        check(f"{key} without ffmpeg")
    use_language(i18n.ENGLISH)
    assert not problems


def test_two_files_stand_side_by_side_without_scrolling(
    qtbot: QtBot, tmp_path: Path, real_font: None
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    save_jpeg(scene(40), media / LONG_NAME.format(0))
    save_jpeg(similar_scene(40, shift=3), media / LONG_NAME.format(1))
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        library.scan()
        library.find_similar()
    worker = open_worker(tmp_path / "library")
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.show()
    window.resize(SMALL)
    window.show_page("similar_image")
    compare = window.reviews["similar_image"].compare
    qtbot.waitUntil(lambda: len(compare.panes) == 2, timeout=WAIT_MS)
    _settle(qtbot, window)
    assert compare.scroll_area.horizontalScrollBar().maximum() == 0
    assert worker.close()


def test_the_window_opens_inside_the_screen(qtbot: QtBot) -> None:
    large = opening_place(QRect(0, 0, 1920, 1040))
    assert large.size() == QSize(1200, 800) and large.left() == 360
    for screen in (QRect(0, 0, 1280, 680), QRect(100, 50, 1093, 574)):
        place = opening_place(screen)
        assert screen.contains(place)
        assert place.height() <= screen.height() - 40  # room for the title bar


def test_buttons_go_on_to_the_next_line_from_the_side_the_language_starts(qtbot: QtBot) -> None:
    holder = QWidget()
    qtbot.addWidget(holder)
    flow = FlowLayout(holder)
    buttons = [QPushButton(f"button {number}") for number in range(6)]
    for button in buttons:
        flow.addWidget(button)
    width = 2 * buttons[0].sizeHint().width() + 20
    for direction in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        holder.setLayoutDirection(direction)
        holder.resize(width, flow.heightForWidth(width))
        flow.setGeometry(holder.rect())
        places = [button.geometry() for button in buttons]
        assert len({place.top() for place in places}) == 3
        assert all(holder.rect().contains(place) for place in places)
        first, second = places[0], places[1]
        assert (first.left() < second.left()) == (direction == Qt.LayoutDirection.LeftToRight)


def test_a_long_path_can_be_broken_and_reads_as_it_was(qtbot: QtBot) -> None:
    path = rf"D:\{LONG_FOLDER}\{'a' * 90}.jpg"
    label = WrapLabel(path)
    qtbot.addWidget(label)
    assert label.text() == path
    assert breakable(path).replace("\u200b", "") == path
    assert max(len(word) for word in breakable(path).split("\u200b")) <= 40
    assert breakable("Ctrl+Z takes it back.") == "Ctrl+Z takes it back."
    assert label.minimumSizeHint().width() < 500


def test_what_is_copied_from_a_label_names_the_file(qtbot: QtBot) -> None:
    path = f"D:/{LONG_FOLDER}/\u200fصور {'a' * 60}.jpg"  # the mark is a part of the name
    label = WrapLabel(i18n.isolate(path))
    qtbot.addWidget(label)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSelection(0, len(QLabel.text(label)))
    assert "\u200b" in label.selectedText()
    qtbot.keyClick(label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text() == path


def test_a_line_of_filled_in_parts_runs_right_to_left_in_arabic() -> None:
    """Its parts are isolated, so without a mark nothing would give the line a direction."""
    i18n.set_language(i18n.ARABIC)
    try:
        assert tr("{subject}: {detail}", subject="x", detail="1").startswith("\u200f")
    finally:
        i18n.set_language(i18n.ENGLISH)
