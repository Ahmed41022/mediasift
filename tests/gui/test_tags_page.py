"""The Tags page on the generated songs of ``tests/media/tag_library.py``."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from mediasift.actions import retag
from mediasift.api import (
    ActionResult,
    Library,
    Spelling,
    SpellingGroup,
    TagFixInfo,
    TagReportInfo,
    TrackProblem,
)
from mediasift.core import ffmpeg
from mediasift.gui import i18n
from mediasift.gui.history import HistoryPage
from mediasift.gui.tags import TagsPage
from mediasift.gui.tags.model import NEW, OLD, TAG, FixModel
from mediasift.gui.tags.text import outcome_text, refusal_text, report_text, why_fix_text
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import open_worker, snapshot
from tests.gui.rtl_support import latin_left, window_texts
from tests.media.tag_library import BOTH, BROKEN, FAIRUZ, FIXES, GARBLED, NO_FORMAT, OLD_TAG
from tests.media.video import requires_ffmpeg


@pytest.fixture
def media(tagged_source: Path, tmp_path: Path) -> Path:
    return shutil.copytree(tagged_source, tmp_path / "media")


@pytest.fixture
def tagged_worker(media: Path, tmp_path: Path) -> Iterator[LibraryWorker]:
    ffmpeg.configure()
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        library.scan()
    made = open_worker(tmp_path / "library")
    yield made
    assert made.close()


@pytest.fixture
def page(qtbot: QtBot, tagged_worker: LibraryWorker) -> TagsPage:
    made = TagsPage(tagged_worker)
    qtbot.addWidget(made)
    made.resize(1100, 700)
    made.show()
    made.confirm = lambda *_: True
    with qtbot.waitSignal(made.checked, timeout=WAIT_MS):
        made.check_button.click()
    return made


def row_of(model: FixModel, media: Path, rel: str, name: str) -> int:
    path = str(media / rel)
    return next(i for i, fix in enumerate(model.rows) if (fix.path, fix.name) == (path, name))


def tick(page: TagsPage, row: int) -> None:
    box = page.model.index(row, TAG)
    assert page.model.setData(box, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_every_fix_is_a_row_and_none_is_ticked(
    page: TagsPage, media: Path, tagged_worker: LibraryWorker
) -> None:
    proposed = {(str(media / rel), name) for rel, tags in FIXES.items() for name in tags}
    assert {(fix.path, fix.name) for fix in page.model.rows} == proposed
    assert page.model.ticked() == {} and not page.fix_button.isEnabled()
    row = row_of(page.model, media, BROKEN, "artist")
    texts = [str(page.model.index(row, column).data()) for column in (OLD, NEW)]
    assert texts == [f'"{GARBLED}"', f'"{FAIRUZ}"']
    assert "files with a proposed fix: 4" in page.summary.text()
    report = page.report.toPlainText()
    assert "Names written in more than one way: " in report
    assert NO_FORMAT in report and "cannot be changed safely" in report  # refused already


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_tick_is_set_with_the_mouse(qtbot: QtBot, page: TagsPage) -> None:
    box = page.table.visualRect(page.model.index(0, TAG))
    spot = QPoint(box.left() + 9, box.center().y())
    qtbot.mouseClick(page.table.viewport(), Qt.MouseButton.LeftButton, pos=spot)
    assert sum(map(len, page.model.ticked().values())) == 1 and page.fix_button.isEnabled()
    page.all_button.click()
    assert sum(map(len, page.model.ticked().values())) == len(page.model.rows)
    page.none_button.click()
    assert not page.fix_button.isEnabled()


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_only_the_ticked_tag_changes_and_the_history_brings_the_file_back(
    qtbot: QtBot, page: TagsPage, media: Path
) -> None:
    before = snapshot(media)
    tick(page, row_of(page.model, media, BOTH, "title"))  # and not its artist
    asked: list[str] = []

    def no(_parent: object, text: str) -> bool:
        asked.append(text)
        return False

    page.confirm = no
    page.fix_button.click()
    assert "Change 1 tag(s) in 1 file(s)?" in asked[0] and "quarantine" in asked[0]
    assert snapshot(media) == before and not page.worker.busy
    page.confirm = lambda *_: True
    with qtbot.waitSignal(page.fixed, timeout=WAIT_MS):
        page.fix_button.click()
    after = snapshot(media)
    assert {name for name in before if before[name] != after.get(name)} == {BOTH}
    assert page.model.rows == []  # the table no longer says what is in the files
    assert "The tags of 1 of 1 files were fixed." in page.result.toPlainText()
    with qtbot.waitSignal(page.checked, timeout=WAIT_MS):
        page.check()
    left = {(Path(fix.path).name, fix.name) for fix in page.model.rows}
    assert (BOTH, "artist") in left and (BOTH, "title") not in left

    history = HistoryPage(page.worker)
    qtbot.addWidget(history)
    history.confirm = lambda *_: True
    with qtbot.waitSignal(history.refreshed, timeout=WAIT_MS):
        history.refresh()
    assert str(history.table.item(0, 1).text()) == "Tags fixed"
    history.undo()
    qtbot.waitUntil(lambda: len(history.sessions) == 2, timeout=WAIT_MS)
    assert snapshot(media) == before
    text = history.details.toPlainText()
    assert "Files with their old tags again: 1" in text
    assert "The old tags are back in 1 of 1 files" in text


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_file_that_turns_out_not_to_be_fixable_is_named_with_the_reason(
    qtbot: QtBot, page: TagsPage, media: Path
) -> None:
    page.all_button.click()
    with qtbot.waitSignal(page.fixed, timeout=60_000):
        page.fix_button.click()
    text = page.result.toPlainText()
    assert "The tags of 3 of 4 files were fixed." in text and "Left as they are: 1" in text
    [line] = [line for line in text.splitlines() if OLD_TAG in line]
    assert line.endswith("the tags of this kind of file cannot be changed safely")


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_the_page_is_arabic(qtbot: QtBot, tagged_worker: LibraryWorker, media: Path) -> None:
    i18n.set_language(i18n.ARABIC)
    page = TagsPage(tagged_worker)
    qtbot.addWidget(page)
    page.confirm = lambda *_: True
    with qtbot.waitSignal(page.checked, timeout=WAIT_MS):
        page.check()
    allowed = [str(media), *FIXES, NO_FORMAT, *(f.before for f in page.model.rows)]
    allowed += [f.after for f in page.model.rows] + ["Björk", "BJörk", "BjörK", "BJÖRK", "björk"]
    allowed += [str(p) for p in media.rglob("*") if p.is_file()] + ["rk"]
    for text in window_texts(page):
        assert not latin_left(text, allowed), text
    page.all_button.click()
    with qtbot.waitSignal(page.fixed, timeout=60_000):
        page.fix_button.click()
    assert not latin_left(page.result.toPlainText(), allowed)


# --- the words, without a library ---


def report(**kw: object) -> TagReportInfo:
    empty: dict[str, object] = dict.fromkeys(
        ("unread", "untagged", "without_title", "without_artist", "without_album"), ()
    ) | dict.fromkeys(("without_track", "spellings", "tracks"), ())
    return TagReportInfo(files=9, **(empty | kw))  # type: ignore[arg-type]


def test_the_report_says_nothing_about_what_is_in_order() -> None:
    assert report_text(report()) == "Nothing is missing or uneven in the tags."


def test_the_report_names_spellings_and_gaps() -> None:
    text = report_text(
        report(
            spellings=(
                SpellingGroup("artist", (Spelling("Björk", 3), Spelling("BJORK", 1)), False),
            ),
            tracks=(
                TrackProblem("Björk", "Debut", None, 5, ((3, 3), (6, 8)), (2,)),
                TrackProblem("Björk", "Post", None, 1, ((1, 4),), ()),  # one song of an album
            ),
        )
    )
    assert 'Artist: "Björk" (3), "BJORK" (1) · separate folders' in text
    assert "Björk – Debut · missing: 3, 6–8 · more than once: 2" in text
    assert "Post" not in text


def test_every_code_with_which_a_file_is_refused_has_words_in_both_languages() -> None:
    codes = {
        word.split('"')[0]
        for word in Path(retag.__file__).read_text(encoding="utf-8").split('code="')[1:]
    } - {"moved_since", "stored_changed"}  # of an undo, which has its own page
    codes |= {"hard_link", "sound_changed", "disk_full", "root_read_only", "file_read_only"}
    for language in (i18n.ENGLISH, i18n.ARABIC):
        i18n.set_language(language)
        for code in codes:
            text = refusal_text(code, "")
            assert text and text != code, code
            assert language == i18n.ENGLISH or not latin_left(text), code
    assert refusal_text("something_new", "the library's words") == "the library's words"


def test_an_early_end_is_said() -> None:
    info = TagFixInfo(
        3, "partial", (ActionResult(1, Path("a.mp3"), "done"),), "the drive is full", 7, ()
    )
    text = outcome_text(info)
    assert "The tags of 1 of 8 files were fixed." in text
    assert "Stopped: the drive is full" in text and "Files that were not reached: 7" in text


def test_a_text_that_only_looks_the_same_is_pointed_out() -> None:
    assert "stored in another form" in why_fix_text("spelling", "Bjo\u0308rk", "Bj\u00f6rk")
    assert "stored in another form" not in why_fix_text("spelling", "BJÖRK", "Björk")
