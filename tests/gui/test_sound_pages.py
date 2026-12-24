"""The "Similar sounds", "Voice notes" and "Same tags" pages on the generated sound library."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from pytestqt.qtbot import QtBot

from mediasift.api import AUDIO_KINDS, AUDIO_TAGS, EXACT, SIMILAR_AUDIO, VOICE_NOTE, Library
from mediasift.core import ffmpeg
from mediasift.gui import i18n
from mediasift.gui.common import no_ffmpeg_text
from mediasift.gui.i18n import ar
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.review import ReviewPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import make_page, open_worker
from tests.gui.rtl_support import latin_left
from tests.media.sound_library import FILES, HINT_TAGS, SONG_TAGS
from tests.media.video import requires_ffmpeg


@pytest.fixture(scope="module")
def searched(sound_source: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A library over the generated sounds, searched and suggested; tests use copies."""
    folder = tmp_path_factory.mktemp("sound-searched") / "library"
    ffmpeg.configure()
    with Library.open(folder) as library:
        library.add_root(sound_source, read_only=True)
        library.scan()
        library.find_audio()
        for kind in AUDIO_KINDS:
            library.suggest(kind)
    return folder


@pytest.fixture
def sound_worker(searched: Path, tmp_path: Path) -> Iterator[LibraryWorker]:
    made = open_worker(shutil.copytree(searched, tmp_path / "library"))
    yield made
    assert made.close()


def _window(qtbot: QtBot, worker: LibraryWorker) -> MainWindow:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.resize(1300, 850)
    window.show()
    window.refresh()
    return window


def _rows(page: ReviewPage) -> list[str]:
    model = page.groups.model
    return [
        str(model.index(row).data(Qt.ItemDataRole.DisplayRole)) for row in range(model.rowCount())
    ]


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_one_search_fills_the_three_pages(qtbot: QtBot, sound_source: Path, tmp_path: Path) -> None:
    folder = tmp_path / "library"
    with Library.open(folder) as library:
        library.add_root(sound_source, read_only=True)
        library.scan()
    worker = open_worker(folder)
    try:
        window = _window(qtbot, worker)
        window.show_page(SIMILAR_AUDIO)
        page = window.reviews[SIMILAR_AUDIO]
        qtbot.waitUntil(lambda: page.groups.empty.isVisibleTo(page), timeout=WAIT_MS)
        assert "One search fills three pages" in page.groups.empty.text()
        page.find_button.click()
        qtbot.waitUntil(lambda: page.message.text() != "", timeout=60_000)
        assert page.message.text() == (
            f"Among {len(FILES)} sound files: 4 groups on Similar sounds, 1 on Voice notes, "
            "1 on Same tags."
        )
        qtbot.waitUntil(lambda: len(_rows(page)) == 4, timeout=WAIT_MS)
        for kind in (VOICE_NOTE, AUDIO_TAGS):  # filled by the same search
            window.show_page(kind)
            other = window.reviews[kind]
            qtbot.waitUntil(lambda p=other: len(_rows(p)) == 1, timeout=WAIT_MS)
    finally:
        assert worker.close()


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_row_has_the_songs_name_and_a_line_for_each_file(
    qtbot: QtBot, sound_worker: LibraryWorker
) -> None:
    page = make_page(qtbot, sound_worker, SIMILAR_AUDIO)
    named = next(row for row in _rows(page) if SONG_TAGS["title"] in row).splitlines()
    assert named[0].startswith("3 files, ") and "to free" in named[0]
    assert named[2] == f"{SONG_TAGS['artist']} – {SONG_TAGS['title']}"
    assert len(named) == 6
    assert all(line.startswith("0:12 · ") for line in named[3:])
    assert any("MP3 " in line and line.endswith("kbit/s") for line in named[3:])


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_song_shows_its_cover_and_a_file_without_one_the_sound_symbol(
    qtbot: QtBot, sound_worker: LibraryWorker
) -> None:
    page = make_page(qtbot, sound_worker, SIMILAR_AUDIO)
    model = page.groups.model
    covered = next(i for i, row in enumerate(_rows(page)) if SONG_TAGS["title"] in row)
    bare = next(i for i, row in enumerate(_rows(page)) if SONG_TAGS["title"] not in row)

    def icon(row: int) -> int:
        found = model.data(model.index(row), Qt.ItemDataRole.DecorationRole)
        assert isinstance(found, QIcon)
        return found.cacheKey()

    symbol = model._plain_icon("audio").cacheKey()
    assert symbol != model._neutral_icon().cacheKey()
    icon(covered)  # asks for it
    qtbot.waitUntil(lambda: icon(covered) != symbol, timeout=WAIT_MS)
    assert icon(bare) == symbol


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_files_with_the_same_tags_are_only_hints(qtbot: QtBot, sound_worker: LibraryWorker) -> None:
    page = make_page(qtbot, sound_worker, AUDIO_TAGS)
    assert page.only_hints.isVisible() and "only alike by their tags" in page.only_hints.text()
    assert not page.suggest_button.isVisible()
    assert HINT_TAGS["title"] in _rows(page)[0] and "to free" not in _rows(page)[0]
    assert page.groups.header.text() == "1 group, only a hint"
    group = page.compare.group
    assert group is not None and len(group.members) == 2
    assert all(m.decision != "remove" for m in group.members)  # though Suggest was run
    similar = make_page(qtbot, sound_worker, SIMILAR_AUDIO)
    assert not similar.only_hints.isVisible() and similar.suggest_button.isVisible()


def _table(page: ReviewPage) -> dict[str, list[str]]:
    """The details, by field, as the table has them."""
    return {row.field: [cell.text for cell in row.cells] for row in page.compare.table.rows}


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_the_details_name_the_song_and_its_format(
    qtbot: QtBot, sound_worker: LibraryWorker
) -> None:
    page = make_page(qtbot, sound_worker, SIMILAR_AUDIO)
    row = next(i for i, text in enumerate(_rows(page)) if SONG_TAGS["title"] in text)
    page.groups.list.setCurrentIndex(page.groups.list.model().index(row, 0))
    qtbot.waitUntil(
        lambda: page.compare.group is not None and len(page.compare.group.members) == 3,
        timeout=WAIT_MS,
    )
    table = _table(page)
    assert sorted(table["audio_codec"]) == ["FLAC", "MP3", "Opus"]
    assert sorted(table["lossless"]) == ["no", "no", "yes"]
    assert sorted(table["cover"]) == ["no", "no", "yes"]
    assert table["artist"].count(str(SONG_TAGS["artist"])) == 2
    assert table["track"].count("1/9") + table["track"].count("1") == 2
    assert all(text.endswith(" kHz") for text in table["sample_rate"])
    assert set(table["channels"]) == {"mono"}


def test_without_ffmpeg_the_sound_pages_say_what_to_do(qtbot: QtBot, tmp_path: Path) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    missing = (tmp_path / "nowhere" / "ffmpeg.exe").as_posix()
    (folder / "config.toml").write_text(
        f'[tools]\nffmpeg = "{missing}"\nffprobe = "{missing}"\n', encoding="utf-8"
    )
    worker = open_worker(folder)
    try:
        window = _window(qtbot, worker)
        for kind in AUDIO_KINDS:
            window.show_page(kind)
            page = window.reviews[kind]
            qtbot.waitUntil(lambda p=page: p.groups.empty.isVisibleTo(p), timeout=WAIT_MS)
            problem = page.groups.ffmpeg_problem
            assert problem is not None and missing in problem
            assert page.groups.empty.text() == no_ffmpeg_text(problem, kind)
            assert page.groups.empty.text().startswith("Sound files cannot be read")
        page.find_groups()
        qtbot.waitUntil(lambda: "Install FFmpeg" in page.message.text(), timeout=WAIT_MS)
        window.show_page(EXACT)
        assert window.reviews[EXACT].groups.ffmpeg_problem is None
    finally:
        assert worker.close()
        ffmpeg.configure()


@pytest.fixture
def arabic() -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.mark.usefixtures("arabic")
@pytest.mark.ffmpeg
@requires_ffmpeg
def test_the_rows_are_arabic_and_keep_a_files_line_left_to_right(
    qtbot: QtBot, sound_worker: LibraryWorker
) -> None:
    window = _window(qtbot, sound_worker)
    window.show_page(SIMILAR_AUDIO)
    assert window.nav.currentItem().text() == ar.CATALOG["Similar sounds"]
    page = window.reviews[SIMILAR_AUDIO]
    qtbot.waitUntil(lambda: len(_rows(page)) == 4, timeout=WAIT_MS)
    for row in _rows(page):
        words = latin_left(row, ["kbit/s", "MP3", "FLAC", "Opus", "PCM"])
        assert not words, row
