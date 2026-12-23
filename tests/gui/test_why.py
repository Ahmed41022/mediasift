""" "Why?" on the review pages: the lines about a group, and opening and closing them by key."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from mediasift.api import (
    AUDIO_TAGS,
    BURST,
    EXACT,
    SIMILAR,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    FileExplanation,
    Library,
    RuleChanges,
    RuleEffect,
)
from mediasift.core import ffmpeg
from mediasift.gui import i18n
from mediasift.gui.compare import why
from mediasift.gui.compare.why import DECIDED, RULE, Line, WhyPanel, why_lines
from mediasift.gui.i18n import ar_reasons, strip_isolates
from mediasift.gui.main_window import use_language
from mediasift.gui.review import ReviewPage
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import build_pictures, make_page, open_worker, press
from tests.gui.rtl_support import latin_left
from tests.match.video_kit import small_library
from tests.media.images import build_exif, save_jpeg, scene
from tests.media.video import requires_ffmpeg

W, ESCAPE = Qt.Key.Key_W, Qt.Key.Key_Escape


@pytest.fixture
def arabic(qtbot: QtBot) -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


# --- the lines, without a window ---


def effect(
    code: str, ahead: bool, reason: str, counted: float = 0.1, *, decided: bool = False
) -> RuleEffect:
    titles = {"oldest": "Date", "name": "File name", "resolution": "Picture size"}
    return RuleEffect(code, titles.get(code, code.title()), ahead, reason, counted, decided)


def explained(file_id: int, name: str, decision: str | None, **more: object) -> FileExplanation:
    known: dict[str, object] = {
        "decided_by": None if decision is None else "auto",
        "reason": "",
        "keeper": False,
        "compared_with": None,
        "rules": (),
        "outdated": False,
    } | more
    return FileExplanation(file_id, Path(name), decision, **known)  # type: ignore[arg-type]


def texts(kind: str, *files: FileExplanation) -> list[str]:
    return [line.text for line in why_lines(kind, files)]


SIZE = effect("resolution", False, "higher resolution (40×30)", 0.5, decided=True)
NAME = effect("name", False, "original camera name", 0.2, decided=True)
DATE = effect("oldest", True, "taken earlier (2021-01-01 10:00)")


def test_the_deciding_rules_come_first_then_what_spoke_for_the_other_file() -> None:
    copy = explained(
        1, "b/copy.jpg", "remove", reason="duplicate of a.jpg", compared_with=2,
        rules=(SIZE, DATE, NAME),
    )  # fmt: skip
    kept = explained(2, "a/a.jpg", "keep", reason="kept: sharper", keeper=True)
    lines = why_lines(SIMILAR, (copy, kept))
    assert [line.text for line in lines] == [
        "a.jpg   ✓ Keep (suggested)",  # the kept file first
        "a",
        "kept: sharper",
        "copy.jpg   ✗ Remove (suggested)",
        "b",
        "duplicate of a.jpg",
        "Compared with the kept file, a.jpg:",
        "This decided, for the kept file:",
        "Picture size: higher resolution (40×30)",
        "File name: original camera name",
        "For this file:",
        "Date: taken earlier (2021-01-01 10:00)",
    ]
    assert [line.style for line in lines[8:]] == [DECIDED, DECIDED, "heading", RULE]


def test_the_kept_file_is_compared_with_the_best_other_one() -> None:
    hard = effect("resolution", True, "higher resolution (40×30), sharper", 1.0, decided=True)
    kept = explained(
        1,
        "a/x.jpg",
        "keep",
        decided_by="user",
        keeper=True,
        compared_with=2,
        rules=(
            hard,
            effect("sharpness", True, "sharper", 0.0),  # said already
            effect("name", True, "original camera name", 0.0),
            effect("shallow_path", False, "shorter path", 0.0),
        ),
    )
    other = explained(2, "b/x.jpg", "remove")
    assert texts(SIMILAR, kept, other)[:9] == [
        "x.jpg   ✓ Keep (your choice)",
        "a",
        # Two files of one name: the whole path says which one is meant.
        f"Compared with {Path('b/x.jpg')}, the best of the others:",
        "This decided, for this file:",
        "Picture size: higher resolution (40×30), sharper",
        "Also for this file:",
        "File name: original camera name",
        "For the other file:",
        "Shallow_Path: shorter path",
    ]


@pytest.mark.usefixtures("arabic")
def test_a_reason_is_read_with_the_path_of_the_file_it_praises() -> None:
    """Only the path tells the folder "Camera, sharper" from a folder and a second reason."""
    rule = effect("prefer_folder", False, "in Camera, sharper", 1.0, decided=True)
    copy = explained(1, "Camera/a.jpg", "remove", compared_with=2, rules=(rule,))
    kept = explained(2, "Camera, sharper/b.jpg", "keep", keeper=True)
    assert f"{i18n.isolate('Camera, sharper')}" in texts(SIMILAR, copy, kept)[-1]


def test_a_title_that_the_reason_repeats_is_not_said_twice() -> None:
    rule = effect("lossless", False, "lossless (FLAC)", 1.0, decided=True)
    copy = explained(1, "a.mp3", "remove", compared_with=2, rules=(rule,))
    kept = explained(2, "b.flac", "keep", keeper=True)
    assert "lossless (FLAC)" in texts(SIMILAR_AUDIO, copy, kept)


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ((), "No rule tells the two apart."),
        ((effect("name", True, "a", 1.0),), "By the rules alone, this file would come first."),
        (
            (effect("name", False, "a", 0.3), effect("oldest", True, "b", 0.1)),
            "By the rules alone, the kept file would come first.",
        ),
        (
            (effect("name", False, "a", 0.2), effect("oldest", True, "b", 0.2)),
            "The rules weigh the same for both files.",
        ),
    ],
)
def test_where_no_rule_decided_it_says_so(rules: tuple[RuleEffect, ...], expected: str) -> None:
    one = explained(1, "a.jpg", "remove", compared_with=2, rules=rules)
    assert expected in texts(SIMILAR, one, explained(2, "b.jpg", "keep", keeper=True))


def test_what_is_out_of_date_or_not_suggested_yet_is_said() -> None:
    one = explained(1, "a.jpg", None, compared_with=2, rules=(SIZE,))
    lines = texts(SIMILAR, one, explained(2, "b.jpg", None, keeper=True))
    assert lines[0] == 'Nothing was suggested for this group yet. Press "Suggest".'
    assert "Compared with b.jpg, the one to keep by the rules:" in lines
    assert "This decided, for the other file:" in lines
    old = explained(1, "a.jpg", "remove", outdated=True)
    lines = texts(SIMILAR, old, explained(2, "b.jpg", "keep", keeper=True))
    assert lines[0].startswith("A new suggestion would differ")
    assert lines.count("Out of date: a new suggestion would differ for this file.") == 1


@pytest.mark.parametrize(
    ("kind", "start"),
    [
        (BURST, "Nothing in a burst is ever suggested for removal."),
        (VIDEO_CLIP, "The full video is kept, and no clip is ever suggested for removal"),
        (AUDIO_TAGS, "Nothing is suggested here: only the tags"),
    ],
)
def test_kinds_where_nothing_is_suggested_say_why(kind: str, start: str) -> None:
    lines = texts(kind, explained(1, "a", "undecided"), explained(2, "b", "undecided"))
    assert lines[0].startswith(start)
    assert not any("Press" in line for line in texts(AUDIO_TAGS, explained(1, "a", None)))


def test_a_very_large_group_is_cut_short(qtbot: QtBot) -> None:
    files = [explained(n, f"{n}.jpg", "remove") for n in range(why.MOST_FILES + 5)]
    files.append(explained(9999, "kept.jpg", "keep", keeper=True))
    lines = why_lines(EXACT, files)
    assert lines[0].text.startswith("kept.jpg") and lines[-1].text == "and 6 more"
    panel = WhyPanel()
    qtbot.addWidget(panel)
    panel.show_lines(lines)
    assert panel.text.toPlainText().split("\n") == [line.text for line in lines]
    assert panel.text.textCursor().position() == 0


def test_a_name_is_text_and_never_markup(qtbot: QtBot) -> None:
    panel = WhyPanel()
    qtbot.addWidget(panel)
    panel.show_lines([Line("file", "<b>a</b><img src='x.png'>&amp;.jpg")])
    assert panel.text.toPlainText() == "<b>a</b><img src='x.png'>&amp;.jpg"


# --- on a page ---


@pytest.fixture(scope="module")
def pictures(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A library with a camera's picture and a small copy of it, suggested; tests use copies."""
    base = tmp_path_factory.mktemp("why")
    picture = scene(7, (800, 600))
    save_jpeg(picture, base / "media" / "Camera" / "IMG_0001.jpg", quality=93, exif=build_exif())
    small = base / "media" / "WhatsApp Images" / "small, sharper.jpg"
    save_jpeg(picture.resize((400, 300)), small, quality=70)
    save_jpeg(scene(30, (800, 600)), base / "media" / "one.jpg")
    save_jpeg(scene(30, (800, 600)).resize((600, 450)), base / "media" / "two.jpg")
    with Library.open(base / "lib") as library:
        library.add_root(base / "media", read_only=False)
        library.scan()
        library.find_similar()
        library.suggest(SIMILAR)
    return base / "lib"


@pytest.fixture
def page(qtbot: QtBot, pictures: Path, tmp_path: Path) -> Iterator[ReviewPage]:
    worker = open_worker(shutil.copytree(pictures, tmp_path / "lib"))
    made = make_page(qtbot, worker, SIMILAR)
    names = {
        group.id for row in range(made.groups.model.rowCount())
        if (group := made.groups.model.group_at(row))
        and any(m.path.name == "IMG_0001.jpg" for m in group.members)
    }  # fmt: skip
    made.groups.select_group(names.pop())
    yield made
    assert worker.close()


def shown(qtbot: QtBot, page: ReviewPage) -> str:
    """What "Why?" says once the library has answered."""
    qtbot.waitUntil(lambda: page.idle, timeout=WAIT_MS)
    return strip_isolates(page.why.text.toPlainText())


def test_w_opens_and_w_or_escape_closes(qtbot: QtBot, page: ReviewPage) -> None:
    assert "W\u00a0why" in page.hint.text() and "(W)" in page.buttons["reviewWhy"].toolTip()
    press(qtbot, page, W, wait=False)
    assert page.why_open and page.why.isVisible() and not page.compare.isVisible()
    assert page.why.text.toPlainText() == "Reading the reasons"
    text = shown(qtbot, page)
    assert text.startswith("IMG_0001.jpg   ✓ Keep (suggested)")
    assert "This decided, for the kept file:\nPlainly better picture: higher resolution" in text
    assert "small, sharper.jpg   ✗ Remove (suggested)" in text
    assert page.why.text.hasFocus()  # the arrows scroll it
    qtbot.keyClick(page.why.text, ESCAPE)
    assert not page.why_open and page.compare.isVisible() and page.hasFocus()
    page.buttons["reviewWhy"].click()
    assert page.why_open
    qtbot.keyClick(page.why.text, W)
    assert not page.why_open
    page.buttons["reviewWhy"].click()
    page.why.close_button.click()
    assert not page.why_open
    shown(qtbot, page)


def test_no_key_decides_about_files_out_of_sight(qtbot: QtBot, page: ReviewPage) -> None:
    press(qtbot, page, W)
    group, before = page.compare.group, shown(qtbot, page)
    keys = (Qt.Key.Key_K, Qt.Key.Key_R, Qt.Key.Key_U, Qt.Key.Key_Down, Qt.Key.Key_Space)
    for key in keys:
        qtbot.keyClick(page.why.text, key)
    assert shown(qtbot, page) == before and page.compare.group is group and not page.can_undo


def test_it_follows_decisions_and_the_selected_group(qtbot: QtBot, page: ReviewPage) -> None:
    press(qtbot, page, W)
    page.compare.set_current(0)
    page.buttons["reviewKeep"].click()  # the bar is still there
    assert "(your choice)" in shown(qtbot, page)
    page.groups.list.setCurrentIndex(page.groups.list.model().index(1, 0))
    if "IMG_0001.jpg" in shown(qtbot, page):
        page.groups.list.setCurrentIndex(page.groups.list.model().index(0, 0))
    assert "one.jpg" in shown(qtbot, page)


def test_an_answer_that_comes_too_late_is_dropped(qtbot: QtBot, page: ReviewPage) -> None:
    hold = threading.Event()
    page.worker.submit("held", lambda _library, _job: hold.wait(20), quiet=True)
    press(qtbot, page, W, wait=False)
    qtbot.keyClick(page.why.text, ESCAPE)
    page.why.show_message("nothing")
    hold.set()
    assert shown(qtbot, page) == "nothing" and not page.why_open


def test_changed_rules_make_the_suggestion_out_of_date(qtbot: QtBot, page: ReviewPage) -> None:
    names = page.compare.members()
    folder = page.worker.directory
    assert folder is not None and len(names) == 2
    off = RuleChanges(
        levels={"lesser_copy": "off", "resolution": "off", "jpeg_quality": "off"}
        | {"sharpness": "off", "metadata": "off", "bytes_per_pixel": "off", "name": "off"},
        folders={"WhatsApp Images": "prefer", "Camera": "avoid"},
    )
    page.worker.submit("rules", lambda library, _job: library.set_keeper_rules(SIMILAR, off))
    press(qtbot, page, W)
    assert "A new suggestion would differ" in shown(qtbot, page)
    # Damaged rules are said, not guessed.
    (folder / "rules.json").write_text("{", encoding="utf-8")
    page.close_why()
    press(qtbot, page, W)
    assert shown(qtbot, page).startswith("The reasons cannot be read: cannot use")


def test_it_waits_behind_the_apply_panel(qtbot: QtBot, page: ReviewPage) -> None:
    page.open_preview()
    page.buttons["reviewWhy"].click()
    assert not page.why_open and page.panel.isVisible()
    qtbot.waitUntil(lambda: not page.worker.busy, timeout=WAIT_MS)
    page.close_panel()


def test_without_a_group_there_is_nothing_to_ask(qtbot: QtBot, tmp_path: Path) -> None:
    worker = open_worker(tmp_path / "empty")
    page = ReviewPage(worker, SIMILAR)
    qtbot.addWidget(page)
    page.show()
    assert not page.buttons["reviewWhy"].isEnabled()
    qtbot.keyClick(page, W)
    assert not page.why_open and worker.close()


def test_a_burst_says_why_nothing_is_suggested(qtbot: QtBot, tmp_path: Path) -> None:
    folder = build_pictures(tmp_path, bursts=True)
    with Library.open(folder) as library:
        library.suggest(BURST)
    worker = open_worker(folder)
    page = make_page(qtbot, worker, BURST)
    press(qtbot, page, W)
    text = shown(qtbot, page)
    assert text.startswith("Nothing in a burst is ever suggested") and "? Undecided" in text
    assert worker.close()


def _no_english(page: ReviewPage, text: str) -> None:
    allowed = {"JPEG", "EXIF", "HDR", "FLAC", "MP3", "Opus", "WAV", "kbit/s", "Mbit/s", "kHz"}
    group = page.compare.group
    assert group is not None
    for member in group.members:
        allowed |= {str(member.path.parent), member.path.name, *member.path.parent.parts}
    assert not latin_left(text, allowed)


@pytest.mark.usefixtures("arabic")
def test_in_arabic_everything_is_arabic_and_right_to_left(qtbot: QtBot, page: ReviewPage) -> None:
    reasons = [strip_isolates(pane.reason.text()) for pane in page.compare.panes]
    assert "نسخة من IMG_0001.jpg" in reasons and any(r.startswith("أُبقي عليه: ") for r in reasons)
    press(qtbot, page, W)
    text = shown(qtbot, page)
    assert ar_reasons.RULE_TITLES["lesser_copy"] in text
    assert "ما حسم الأمر لصالح الملف المُبقى عليه:" in text
    _no_english(page, text)
    block = page.why.text.document().begin()
    while block.isValid():
        assert block.blockFormat().layoutDirection() == Qt.LayoutDirection.RightToLeft
        block = block.next()


@pytest.mark.usefixtures("arabic")
def test_the_file_moved_to_comes_into_view_in_arabic(qtbot: QtBot, page: ReviewPage) -> None:
    """Else the reason of the last file could not be read by keyboard."""
    compare = page.compare
    compare.scroll_area.setFixedWidth(400)  # room for one pane of 320
    room = compare.scroll_area.viewport()
    bar = compare.scroll_area.horizontalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 100, timeout=WAIT_MS)
    for index in (1, 0, 1):
        compare.set_current(index)
        pane = compare.panes[index]
        left = pane.mapTo(room, QPoint(0, 0)).x()
        assert left >= 0 and left + pane.width() <= room.width(), index


# --- the real reasons of videos and sounds ---


@pytest.fixture(scope="module")
def videos(tmp_path_factory: pytest.TempPathFactory) -> Path:
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("why-videos")
    small_library(base / "media")
    with Library.open(base / "lib") as library:
        library.add_root(base / "media")
        library.scan()
        library.find_videos()
        library.find_clips()
        for kind in (SIMILAR_VIDEO, VIDEO_CLIP):
            library.suggest(kind)
    return base / "lib"


@pytest.fixture(scope="module")
def sounds(sound_source: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    ffmpeg.configure()
    folder = tmp_path_factory.mktemp("why-sounds") / "lib"
    with Library.open(folder) as library:
        library.add_root(sound_source, read_only=False)
        library.scan()
        library.find_audio()
        for kind in (SIMILAR_AUDIO, AUDIO_TAGS):
            library.suggest(kind)
    return folder


@pytest.mark.ffmpeg
@requires_ffmpeg
@pytest.mark.usefixtures("arabic")
@pytest.mark.parametrize(
    ("library", "kind"),
    [
        ("videos", SIMILAR_VIDEO),
        ("videos", VIDEO_CLIP),
        ("sounds", SIMILAR_AUDIO),
        ("sounds", AUDIO_TAGS),
    ],
)
def test_videos_and_sounds_are_explained_in_arabic(
    qtbot: QtBot, request: pytest.FixtureRequest, tmp_path: Path, library: str, kind: str
) -> None:
    worker = open_worker(shutil.copytree(request.getfixturevalue(library), tmp_path / "lib"))
    page = make_page(qtbot, worker, kind)
    press(qtbot, page, W)
    for row in range(page.groups.model.rowCount()):
        page.groups.list.setCurrentIndex(page.groups.list.model().index(row, 0))
        text = shown(qtbot, page)
        assert text and "{" not in text
        _no_english(page, text)
    assert os.path.basename(str(page.compare.members()[0].path)) in text
    assert worker.close()
