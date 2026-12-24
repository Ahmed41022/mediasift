"""The check of the window: it passes on this one, and a page that fails is named."""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Mapping

import pytest

from mediasift.gui import check, i18n
from mediasift.gui.history import HistoryPage
from mediasift.gui.main_window import MainWindow
from mediasift.gui.tags import TagsPage


def never(_result: Mapping[str, object]) -> None:
    raise AssertionError("the check took too long")


def look() -> dict[str, object]:
    return check.check_window(never)


def failures(found: Mapping[str, object]) -> list[str]:
    listed = found["failures"]
    assert isinstance(listed, list)
    return listed


def test_every_page_in_every_language(qapp: object) -> None:
    before = sys.excepthook, threading.excepthook, list(logging.getLogger("mediasift").handlers)
    i18n.set_language("ar")
    found = look()
    assert found["ok"], found["failures"]
    pages = found["pages"]
    assert isinstance(pages, dict) and set(pages) == set(i18n.languages())
    assert pages["en"] == pages["ar"] and len(pages["en"]) >= 15
    assert i18n.language() == "ar"  # as it was
    after = sys.excepthook, threading.excepthook, list(logging.getLogger("mediasift").handlers)
    assert after == before


def test_a_page_that_raises_is_named(qapp: object, monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(_self: object) -> None:
        raise KeyError("a file that is not there")

    monkeypatch.setattr(HistoryPage, "refresh", fails)
    found = look()
    assert not found["ok"]
    assert any("'history'" in line and "KeyError" in line for line in failures(found))


def test_an_error_on_a_thread_or_in_the_log_counts(
    qapp: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails() -> None:
        raise OSError("on a thread")

    def page(_self: object) -> None:
        thread = threading.Thread(target=fails)
        thread.start()
        thread.join()
        logging.getLogger("mediasift.gui").error("only in the log")

    monkeypatch.setattr(TagsPage, "refresh", page, raising=False)
    said = "\n".join(failures(look()))
    assert "on a thread" in said and "only in the log" in said


def test_a_missing_file_of_the_phone_page_is_noticed(
    qapp: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediasift.web import server

    def missing() -> dict[str, bytes]:
        raise server.PhoneServerError("a file of the phone page is missing")

    monkeypatch.setattr(server, "_page_files", missing)
    assert any("phone's page in 'ar'" in line for line in failures(look()))


def test_a_library_that_does_not_open_is_told(
    qapp: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediasift.api import Library

    def fails(*_: object, **__: object) -> Library:
        raise OSError("no migrations")

    monkeypatch.setattr(Library, "open", fails)
    assert "start: an empty library cannot be opened: no migrations" in failures(look())


def test_a_window_that_hangs_ends_the_process(
    qapp: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[Mapping[str, object]] = []
    ended: list[int] = []
    real = MainWindow.show_page

    def hangs(self: MainWindow, key: str) -> None:
        if key == "rules" and not ended:
            until = time.monotonic() + 30
            while not ended and time.monotonic() < until:
                time.sleep(0.01)
        real(self, key)

    monkeypatch.setattr(MainWindow, "show_page", hangs)
    check.check_window(told.append, limit=2.0, end=ended.append)
    assert ended == [1]
    assert "page 'rules' in 'en'" in failures(told[0])[0]
