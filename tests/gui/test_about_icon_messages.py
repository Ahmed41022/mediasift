"""The About box, the window's icon, and the library's messages in the window's language."""

from __future__ import annotations

import errno
import re
import string
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from mediasift import __version__
from mediasift.api import Library, MediaSiftError, check_template
from mediasift.gui import about, i18n
from mediasift.gui.common import describe_error, no_ffmpeg_text
from mediasift.gui.i18n import ar, strip_isolates
from mediasift.gui.icons import app_icon
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.messages import _KNOWN, library_text
from mediasift.gui.worker import LibraryWorker
from tests.gui.rtl_support import latin_left


@pytest.fixture
def arabic(qtbot: QtBot) -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


def raised(call: object) -> MediaSiftError:
    assert callable(call)
    with pytest.raises(MediaSiftError) as info:
        call()
    return info.value


def said(error: BaseException) -> str:
    return strip_isolates(describe_error(error))


def test_every_known_message_is_given_the_parts_it_asks_for() -> None:
    for pattern, template in _KNOWN:
        groups = set(re.compile(pattern).groupindex) | {"setting", "ext", "on", "off"}
        asked = {name for _, name, _, _ in string.Formatter().parse(template) if name}
        assert asked <= groups, template


@pytest.mark.usefixtures("arabic")
def test_what_the_library_refuses_is_said_in_arabic(tmp_path: Path) -> None:
    media = tmp_path / "media"
    (media / "inside").mkdir(parents=True)
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        overlap = raised(lambda: library.add_root(media / "inside"))
        again = raised(lambda: library.add_root(media))
        busy = raised(lambda: Library.open(tmp_path / "library"))
    for error, names in (
        (overlap, [media / "inside", media]),
        (again, [media]),
        (busy, [tmp_path / "library"]),
    ):
        text = said(error)
        assert text != str(error)
        for name in names:
            assert str(name.resolve()) in text or str(name) in text
        assert latin_left(text, [str(n) for n in (*names, *(n.resolve() for n in names))]) in (
            "",
            "MediaSift",
        )


@pytest.mark.usefixtures("arabic")
def test_damaged_settings_and_templates_are_said_in_arabic(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    (folder / "config.toml").write_text("[tools]\nffmpeg = 3\n", encoding="utf-8")
    text = said(raised(lambda: Library.open(folder)))
    assert str(folder / "config.toml") in text and "tools.ffmpeg" in text
    assert "expected" not in text

    for template in ("", "{year", "{nothing}{ext}", "{year}"):
        problem = check_template(template)
        assert problem is not None
        assert library_text(problem) != problem, problem


@pytest.mark.usefixtures("arabic")
def test_a_full_disk_and_a_missing_ffmpeg_are_said_in_arabic() -> None:
    full = OSError(errno.ENOSPC, "No space left on device")
    assert said(full) == ar.CATALOG["The disk is full. Free some space and try again."]
    refused = PermissionError(errno.EACCES, "Access is denied", "/photos/a.jpg")
    assert "/photos/a.jpg" in said(refused) and "denied" not in said(refused)
    both = (
        "ffmpeg was not found on PATH: install FFmpeg, or set [tools] ffmpeg; "
        "ffprobe was not found at /opt/x (the [tools] ffprobe setting)"
    )
    text = strip_isolates(no_ffmpeg_text(both))
    assert "was not found" not in text and "/opt/x" in text


@pytest.mark.usefixtures("arabic")
def test_an_unknown_message_is_said_by_its_kind_with_its_own_words() -> None:
    from mediasift.core.errors import SafetyError

    text = said(SafetyError("something new about /a/b", code="new"))
    assert text.endswith("something new about /a/b") and text != "something new about /a/b"


def test_english_stays_as_the_library_says_it() -> None:
    assert library_text("/a is not a folder") == "/a is not a folder"


def test_the_icon_is_drawn_from_the_one_picture(qtbot: QtBot) -> None:
    image = app_icon().pixmap(64, 64).toImage()
    assert image.pixelColor(2, 32).name() == "#0a58a6"  # the blue square
    assert image.pixelColor(40, 40).name() == "#ffffff"


def test_the_about_box_says_what_the_program_is(
    qtbot: QtBot, worker: LibraryWorker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    assert not window.windowIcon().isNull()
    window.about_action.trigger()
    box = window.about
    assert box is not None and box.isVisible() and box.notices.isHidden()
    everything = "\n".join(label.text() for label in box.findChildren(about.QLabel))
    for words in (__version__, "MIT licence, Copyright Ahmed Ragab", "LGPL", "PySide6"):
        assert words in everything
    licence = Path(__file__).resolve().parents[2] / "LICENSE"
    assert "Copyright (c) 2026 Ahmed Ragab" in licence.read_text(encoding="utf-8")

    box.notices_button.click()  # installed with pip: the parts and their versions
    text = box.notices.toPlainText()
    assert not box.notices.isHidden() and box.notices.isReadOnly()
    assert "PySide6-Essentials " in text and "numpy " in text
    assert box.width() <= 1000 and box.height() <= 560

    (tmp_path / about.NOTICES_FILE).write_text("the licences of everything", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "mediasift-window.exe"))
    assert about.notices_text() == "the licences of everything"
    (tmp_path / about.NOTICES_FILE).unlink()
    assert str(tmp_path) in about.notices_text()
    box.close_button.click()


def test_the_about_entry_follows_the_language(
    qtbot: QtBot, worker: LibraryWorker, arabic: None
) -> None:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    assert window.about_action.text() == ar.CATALOG["About"]
    assert QApplication.instance() is not None
