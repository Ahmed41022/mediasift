"""Small things seen in the window: counts of one, an empty line, long paths, waveforms that
could hardly be seen, and tables whose main column was the narrow one."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QHeaderView, QVBoxLayout, QWidget
from pytestqt.qtbot import QtBot

from mediasift.api import Waveform
from mediasift.gui import i18n
from mediasift.gui.compare.waves import Lane, Placed, contrast, wave_colour
from mediasift.gui.flow import ElidedLabel, Notice
from mediasift.gui.history import WHAT, HistoryPage
from mediasift.gui.importing.page import ImportPage
from mediasift.gui.organize.model import DESTINATION, SOURCE
from mediasift.gui.organize.page import OrganizePage
from mediasift.gui.worker import LibraryWorker
from tests.gui.rtl_support import gui_tr_calls

# --- "1 files" ------------------------------------------------------------------------

_BARE_PLURAL = re.compile(r"\{(\w+)\}(?: new| more| imported| longer)? (files|groups|videos)\b")
# A library's own sentence, known by its words, and texts whose number is never one.
_NEVER_ONE = {
    "Files {first} to {last} of {count} are shown. Left and Right go on to the others. Keep (K) "
    "marks all the others remove, those not shown included.",
}


@pytest.fixture
def arabic() -> Iterator[None]:
    i18n.set_language(i18n.ARABIC)
    yield
    i18n.set_language(i18n.ENGLISH)


@pytest.mark.parametrize(("count", "said"), [(0, "0 files"), (1, "1 file"), (21, "21 files")])
def test_the_number_picks_the_word(count: int, said: str) -> None:
    assert i18n.tr("{count} {count:file|files}", count=count) == said


def test_each_number_of_a_text_picks_its_own_words() -> None:
    text = "{count} {count:file|files} in {groups} {groups:group|groups}"
    assert i18n.tr(text, count=1, groups=2) == "1 file in 2 groups"
    assert i18n.tr(text, count=2, groups=1) == "2 files in 1 group"


@pytest.mark.usefixtures("arabic")
def test_arabic_needs_no_choice_and_an_untranslated_text_still_reads() -> None:
    assert i18n.strip_isolates(i18n.tr("{count} {count:file|files}", count=1)) == "عدد الملفات: 1"
    untranslated = "{count} {count:barrel|barrels}"
    assert i18n.strip_isolates(i18n.tr(untranslated, count=1)) == "1 barrel"


def test_no_text_of_the_window_puts_a_bare_plural_after_a_number() -> None:
    texts, _ = gui_tr_calls()
    bare = {text for text in texts if _BARE_PLURAL.search(text) or "(s)" in text}
    assert not bare - _NEVER_ONE


# --- the empty line on the review pages ----------------------------------------------


def test_a_notice_takes_no_room_until_it_says_something(qtbot: QtBot) -> None:
    page = QWidget()
    qtbot.addWidget(page)
    layout = QVBoxLayout(page)
    notice = Notice()
    layout.addWidget(notice)
    page.show()
    assert notice.isHidden()
    notice.setText("This is the last group.")
    assert notice.isVisible()
    notice.setText("")
    assert notice.isHidden()


# --- long paths ----------------------------------------------------------------------


@pytest.mark.parametrize("language", ["en", "ar"])
def test_a_folder_too_long_for_its_room_keeps_its_end(qtbot: QtBot, language: str) -> None:
    folder = Path("/home/sara/Music/The Paper Boats/Harbour Lights/Singles and rarities")
    i18n.set_language(language)
    try:
        label = ElidedLabel(folder)
        qtbot.addWidget(label)
        label.show()
        label.resize(220, 20)
        shown = i18n.strip_isolates(label.text())
    finally:
        i18n.set_language("en")
    assert "…" in shown and shown.endswith("rarities")
    assert label.fontMetrics().horizontalAdvance(shown) <= 220


# --- waveforms -----------------------------------------------------------------------


def _palette(base: str, text: str, highlight: str) -> QPalette:
    palette = QPalette()
    for role, colour in (("Base", base), ("Text", text), ("Highlight", highlight)):
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
    return palette


PALETTES = {
    "light": _palette("#ffffff", "#000000", "#308cc6"),
    "dark": _palette("#1f1f1f", "#eeeeee", "#2a6fb8"),
    "windows dark": _palette("#2d2d2d", "#ffffff", "#0078d4"),
}


@pytest.mark.parametrize("name", PALETTES)
def test_waveforms_stand_out_and_the_chosen_one_most(name: str) -> None:
    palette = PALETTES[name]
    ground = palette.color(QPalette.ColorRole.Base)
    quiet = contrast(wave_colour(palette, False), ground)
    chosen = contrast(wave_colour(palette, True), ground)
    assert 3.0 <= quiet < 4.0
    assert chosen >= 4.5


def test_contrast_is_that_of_wcag() -> None:
    assert contrast(QColor("#000000"), QColor("#ffffff")) == pytest.approx(21.0)
    assert contrast(QColor("#777777"), QColor("#ffffff")) == pytest.approx(4.48, abs=0.01)


@pytest.mark.parametrize("name", PALETTES)
def test_the_drawn_waveform_of_a_file_not_chosen_can_be_seen(qtbot: QtBot, name: str) -> None:
    lane = Lane()
    qtbot.addWidget(lane)
    lane.setPalette(PALETTES[name])
    lane.resize(200, 64)
    lane.set_placed(Placed(0.0, 10.0), 10.0)
    lane.show_wave(Waveform(peaks=((-0.9, 0.9),) * 200, duration=10.0))
    picture = lane.grab().toImage()
    wave = picture.pixelColor(100, 20)
    ground = PALETTES[name].color(QPalette.ColorRole.Base)
    assert contrast(wave, ground) >= 2.9  # the faint ground of the file's span lies under it


# --- tables --------------------------------------------------------------------------


@pytest.fixture
def worker(tmp_path: Path, qapp: QApplication) -> Iterator[LibraryWorker]:
    made = LibraryWorker.for_path(tmp_path / "library")
    yield made
    made.close()


def test_the_history_gives_its_room_to_what_happened(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = HistoryPage(worker)
    qtbot.addWidget(page)
    header = page.table.horizontalHeader()
    modes = [header.sectionResizeMode(column) for column in range(page.table.columnCount())]
    assert modes[WHAT] == QHeaderView.ResizeMode.Stretch
    others = modes[:WHAT] + modes[WHAT + 1 :]
    assert set(others) == {QHeaderView.ResizeMode.ResizeToContents}


@pytest.mark.parametrize("kind", [OrganizePage, ImportPage])
def test_the_two_paths_of_a_preview_share_what_the_other_columns_leave(
    qtbot: QtBot, worker: LibraryWorker, kind: type[OrganizePage | ImportPage]
) -> None:
    page = kind(worker)
    qtbot.addWidget(page)
    page.resize(830, 500)
    page.show()
    header = page.table.horizontalHeader()
    for column in (SOURCE, DESTINATION):
        assert header.sectionResizeMode(column) == QHeaderView.ResizeMode.Stretch
        assert header.sectionSize(column) > 200
