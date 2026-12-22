"""Organizing music in the window, and what the History page says about it and about tags."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from mediasift.api import MUSIC_TEMPLATE, ORGANIZE_TEMPLATE, Library, SessionInfo
from mediasift.core import ffmpeg
from mediasift.gui import i18n
from mediasift.gui.history import HistoryPage, confirmation_text, describe_session, what_it_was
from mediasift.gui.organize import OrganizePage
from mediasift.gui.organize.model import DATE, DATE_SOURCE, DESTINATION, NOTES
from mediasift.gui.worker import LibraryWorker
from tests.actions.move_kit import files_below
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import open_worker
from tests.gui.rtl_support import latin_left, window_texts
from tests.media.sound_library import BESIDE, FLAC, MP3, NOTE, OPUS, SONG_TAGS
from tests.media.video import requires_ffmpeg

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@pytest.fixture
def media(sound_source: Path, tmp_path: Path) -> Path:
    """Three formats of one song (one of them without tags), a cover, lyrics, a voice note."""
    folder = tmp_path / "media"
    for rel in (FLAC, MP3, OPUS, NOTE, *BESIDE):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sound_source / rel, folder / rel)
    return folder


@pytest.fixture
def worker_on(media: Path, tmp_path: Path) -> Iterator[LibraryWorker]:
    ffmpeg.configure()
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        library.scan()
    made = open_worker(tmp_path / "library")
    yield made
    assert made.close()


@pytest.fixture
def page(qtbot: QtBot, worker_on: LibraryWorker, media: Path) -> OrganizePage:
    made = OrganizePage(worker_on)
    qtbot.addWidget(made)
    made.resize(1000, 700)
    made.show()
    made.target_edit.setText(str(media / "Music"))
    made.confirm = lambda *_: True
    return made


def preview(qtbot: QtBot, page: OrganizePage) -> None:
    with qtbot.waitSignal(page.previewed, timeout=WAIT_MS):
        page.preview()


def test_photos_and_videos_come_first_and_leave_the_music_alone(
    qtbot: QtBot, page: OrganizePage
) -> None:
    assert page.pictures_radio.isChecked() and page.template == ORGANIZE_TEMPLATE
    assert not page.untagged_box.isVisible()
    preview(qtbot, page)
    assert page.plan is not None
    assert [move.path.name for move in page.plan.moves] == [Path(BESIDE[0]).name]


def test_music_is_filed_by_its_tags(qtbot: QtBot, page: OrganizePage, media: Path) -> None:
    page.music_radio.click()
    assert page.template == MUSIC_TEMPLATE and page.untagged_box.isVisible()
    assert page.table.isColumnHidden(DATE) and page.table.isColumnHidden(DATE_SOURCE)
    assert not page.table.isColumnHidden(NOTES)
    assert "{albumartist}" in page.hint.text() and "{year}" not in page.hint.text()
    preview(qtbot, page)
    assert page.plan is not None and len(page.plan.moves) == 2
    shown = str(page.model.index(0, DESTINATION).data())
    folder = media / "Music" / str(SONG_TAGS["artist"]) / str(SONG_TAGS["album"])
    assert shown.startswith(str(folder))
    # What stays: the files without tags as one count, and the cover and the lyrics.
    assert page.left_out.toPlainText().splitlines()[0] == (
        "Without artist, album and title (voice notes, recordings), so they stay: 2"
    )
    assert NOTE.split("/")[1] not in page.left_out.toPlainText()
    assert page.leftovers.isVisible() and page.leftovers.text().endswith(": 1")
    assert str(media / "Songs") in page.leftovers.toolTip()

    page.untagged_box.click()  # another plan: the one on show is dropped
    assert page.plan is None and not page.run_button.isEnabled()
    preview(qtbot, page)
    assert len(page.plan.moves) == 4 and not page.left_out.isVisible()


def test_each_choice_keeps_its_own_template(qtbot: QtBot, page: OrganizePage) -> None:
    page.template_edit.setText("{year}/{name}{ext}")
    page.music_radio.click()
    page.template_edit.setText("{artist}/{title}{ext}")
    page.pictures_radio.click()
    assert page.template == "{year}/{name}{ext}" and not page.table.isColumnHidden(DATE)
    page.music_radio.click()
    assert page.template == "{artist}/{title}{ext}"
    page.use_default_template()
    assert page.template == MUSIC_TEMPLATE


def test_a_change_while_the_plan_is_made_drops_it(qtbot: QtBot, page: OrganizePage) -> None:
    page.preview()
    page.music_radio.click()
    qtbot.waitUntil(lambda: not page.worker.busy, timeout=WAIT_MS)
    qtbot.wait(50)
    assert page.plan is None and page.model.rowCount() == 0


def test_music_is_moved_and_put_back_from_the_history(
    qtbot: QtBot, page: OrganizePage, media: Path
) -> None:
    before = files_below(media)
    page.music_radio.click()
    preview(qtbot, page)
    asked: list[str] = []
    page.confirm = lambda _parent, text: bool(asked.append(text)) or True
    with qtbot.waitSignal(page.organized, timeout=WAIT_MS) as done:
        page.organize()
    assert done.args is not None and done.args[0].count("done") == 2
    assert "covers, lyrics or playlists stay behind" in asked[0]
    assert (media / BESIDE[0]).exists() and not (media / FLAC).exists()

    history = HistoryPage(page.worker)
    qtbot.addWidget(history)
    history.confirm = lambda *_: True
    with qtbot.waitSignal(history.refreshed, timeout=WAIT_MS):
        history.refresh()
    [session] = history.sessions
    assert history.selected_session() == session
    assert what_it_was(session) == f"Music organized into {media / 'Music'}"
    history.undo()
    qtbot.waitUntil(lambda: len(history.sessions) == 2, timeout=WAIT_MS)
    assert files_below(media) == before


# --- the words of the history, without a library ---


def _session(number: int, kind: str, state: str = "done", **summary: object) -> SessionInfo:
    from datetime import UTC, datetime

    now = datetime(2024, 1, 1, tzinfo=UTC)
    return SessionInfo(number, kind, state, now, now, {"counts": {"done": 3}, **summary})


def test_fixed_tags_are_not_called_a_removal() -> None:
    fixed = _session(4, "retag", stopped="the drive is full")
    text = describe_session(fixed)
    assert "Tags fixed" in text and "Files whose tags were fixed: 3" in text
    assert "originals are in the quarantine" in text and "Stopped: the drive is full" in text
    assert "Removal" not in text and "restored" not in text
    for state in ("done", "partially_undone"):
        question = confirmation_text(_session(4, "retag", state))
        assert "original" in question and "with the" in question and "removed from" not in question


def test_an_undo_says_what_it_undid() -> None:
    undo = _session(5, "undo", undo_of=4)
    assert "Files restored: 3" in describe_session(undo)
    assert "Files with their old tags again: 3" in describe_session(undo, "retag")


def test_the_music_choice_is_arabic(qtbot: QtBot, page: OrganizePage, media: Path) -> None:
    i18n.set_language(i18n.ARABIC)
    made = OrganizePage(page.worker)
    qtbot.addWidget(made)
    made.target_edit.setText(str(media / "Music"))
    made.music_radio.setChecked(True)
    preview(qtbot, made)
    from mediasift.gui.organize.text import MUSIC_FIELDS

    allowed = [MUSIC_FIELDS, MUSIC_TEMPLATE, str(media), *(str(m.path) for m in made.plan.files)]
    allowed += [str(media / "Songs")]
    allowed += [str(m.destination) for m in made.plan.files]
    allowed += [note for m in made.plan.files for note in (*m.changes, m.note) if note]
    for text in window_texts(made):
        assert not latin_left(text, allowed), text
