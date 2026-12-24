"""Starting the window, and saying it when that does not work."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import types
from collections.abc import Iterator
from functools import partial
from pathlib import Path

import pytest

from mediasift.core import bundle
from mediasift.gui import app as app_module
from mediasift.gui import sound, start


@pytest.fixture
def boxes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What message boxes would say. None is opened."""
    said: list[str] = []
    monkeypatch.setattr(start, "_nobody_looks", lambda: False)
    monkeypatch.setattr(start, "_qt_box", lambda text, error: said.append(text) or True)
    monkeypatch.setattr(start, "_system_box", lambda text, error: said.append(f"system: {text}"))
    return said


@pytest.fixture
def hooks() -> Iterator[None]:
    before = sys.excepthook, threading.excepthook
    yield
    sys.excepthook, threading.excepthook = before


def test_the_choices_reach_the_window(monkeypatch: pytest.MonkeyPatch, hooks: None) -> None:
    opened: list[object] = []
    monkeypatch.setattr(
        app_module, "run", lambda library, language: opened.append((library, language)) or 5
    )
    assert start.start(["--library", "D:/مكتبة", "--language", "ar"]) == 5
    assert start.start([]) == 5
    assert opened == [("D:/مكتبة", "ar"), (None, None)]


@pytest.mark.parametrize("arguments", [["--nonsense"], ["--language", "xx"]])
def test_a_wrong_option_is_said_in_a_box(boxes: list[str], arguments: list[str]) -> None:
    assert start.start(arguments) == 2
    assert arguments[-1] in boxes[0] and "usage" in boxes[0]


def test_an_error_at_the_start_is_said_in_a_box(
    boxes: list[str], hooks: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_: object, **__: object) -> int:
        raise RuntimeError("the disk is on fire")

    monkeypatch.setattr(app_module, "run", fails)
    assert start.start([]) == 1
    assert len(boxes) == 1 and "the disk is on fire" in boxes[0]


def test_without_qt_the_system_says_it(boxes: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start, "_qt_box", lambda text, error: False)
    start.tell("no Qt")
    assert boxes == ["system: no Qt"]


def test_no_box_where_nobody_could_close_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def box(*_: object, **__: object) -> bool:
        raise AssertionError("a box that waits for ever")

    monkeypatch.setattr(start, "_qt_box", box)
    monkeypatch.setattr(start, "_system_box", box)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    start.tell("said")
    start.tell_without_qt("said")


def test_last_words_of_qt_are_said(boxes: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Qt ends the process right after them, on Windows with a box that a check cannot close."""
    from PySide6.QtCore import QtMsgType

    ended: list[int] = []
    monkeypatch.setattr(start, "give_up", partial(start.give_up, end=ended.append))
    app_module._say_last_words(QtMsgType.QtWarningMsg, None, "a warning")  # type: ignore[arg-type]
    assert boxes == [] and ended == []
    app_module._say_last_words(QtMsgType.QtFatalMsg, None, "no xcb")  # type: ignore[arg-type]
    assert len(boxes) == 1 and "no xcb" in boxes[0]
    assert ended == [1]


def test_without_a_platform_plugin_a_check_ends_and_says_why(tmp_path: Path) -> None:
    """In a process of its own, as Qt really ends it. No box: nobody could close it."""
    file = tmp_path / "check.json"
    environment = {**os.environ, "QT_QPA_PLATFORM": "nonsense"}
    done = subprocess.run(
        [sys.executable, "-m", "mediasift.gui", "--check", str(file)],
        env=environment,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 1, done.stderr
    found = json.loads(file.read_text(encoding="utf-8"))
    assert found["ok"] is False and "platform plugin" in found["failures"][0]


def test_in_a_package_nobody_is_told_to_use_pip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start, "pyside_missing", lambda: True)
    problem = ModuleNotFoundError("No module named 'PySide6'")
    assert "pip install" in start.why_no_window(problem)
    monkeypatch.setattr(bundle, "bundled", lambda: True)
    assert "pip" not in start.why_no_window(problem)
    assert "Install it again" in start.why_no_window(problem)


def test_linux_without_a_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("QT_QPA_PLATFORM", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(start, "sys", types.SimpleNamespace(platform="linux"))
    assert start.no_screen() is not None
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert start.no_screen() is None


def test_errors_nobody_catches_are_logged(hooks: None, caplog: pytest.LogCaptureFixture) -> None:
    sys.excepthook = threading.excepthook = lambda *_: None
    start.write_errors_to_log()

    def fails() -> None:
        raise ValueError("on a thread")

    with caplog.at_level(logging.ERROR, logger="mediasift"):
        thread = threading.Thread(target=fails)
        thread.start()
        thread.join()
        error = ValueError("in a slot")
        sys.excepthook(ValueError, error, None)
    assert "on a thread" in caplog.text and "in a slot" in caplog.text


def test_a_check_that_cannot_begin_is_written_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediasift.gui import check

    def fails(_on_time_out: object) -> dict[str, object]:
        raise RuntimeError("no window at all")

    monkeypatch.setattr(check, "check_window", fails)
    file = tmp_path / "فحص.json"
    assert start.start(["--check", str(file)]) == 1
    found = json.loads(file.read_text(encoding="utf-8"))
    assert found["ok"] is False and "no window at all" in found["failures"][0]


def test_the_parts_for_doctor(monkeypatch: pytest.MonkeyPatch) -> None:
    assert start.window_part().state == "ready"
    monkeypatch.setattr(sound, "how_played", lambda: None)
    assert start.sound_part().state == "missing"
    monkeypatch.setattr(start, "pyside_missing", lambda: True)
    part = start.window_part()
    assert part.state == "missing" and "PySide6-Essentials" in part.advice
