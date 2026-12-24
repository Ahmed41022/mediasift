"""Asking the two threads that own a library, and what a phone hears when they do not answer."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest

from mediasift.api import JobCancelled, Library, LibraryBusy
from mediasift.core.errors import LibraryError
from mediasift.web.errors import Dropped, Refused
from mediasift.web.waiting import LibraryReader, LibraryWriter


@pytest.fixture
def reader(tmp_path: Path) -> Iterator[LibraryReader]:
    Library.open(tmp_path / "lib").close()
    reader = LibraryReader(tmp_path / "lib", 0.3, threading.Event())
    reader.start()
    yield reader
    reader.stop()
    reader.thread.join(10)
    assert not reader.thread.is_alive()


def refusal(call: Callable[[], Any]) -> str:
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.code


def test_the_reader_cannot_write(reader: LibraryReader) -> None:
    assert reader.ask(lambda library: library.writable) is False
    with pytest.raises(LibraryError):
        reader.ask(lambda library: library.decide_many(1, {1: "keep"}))
    assert reader.ask(lambda _: threading.current_thread()) is reader.thread


def test_a_question_that_waits_too_long_is_never_looked_at(reader: LibraryReader) -> None:
    end, asked = threading.Event(), list[int]()
    assert refusal(lambda: reader.ask(lambda _: end.wait(10))) == "busy"
    assert refusal(lambda: reader.ask(lambda _: asked.append(1))) == "busy"
    end.set()
    assert reader.ask(lambda _: "again") == "again" and asked == []


def test_a_reader_that_stops_answers_nobody(reader: LibraryReader) -> None:
    end = threading.Event()
    threading.Timer(0.1, reader._stopping.set).start()
    with pytest.raises(Dropped):
        reader.ask(lambda _: end.wait(10))
    end.set()


def writer(write: Callable[[Any], Future[Any]], patience: float = 0.2) -> LibraryWriter:
    return LibraryWriter(write, patience, threading.Event())


@pytest.mark.parametrize("error", [JobCancelled("closed"), LibraryBusy("another program")])
def test_work_that_the_window_gave_up_is_busy(error: Exception) -> None:
    future: Future[Any] = Future()
    future.set_exception(error)
    assert refusal(lambda: writer(lambda _: future).run(lambda _: 1)) == "busy"


def test_work_that_never_begins_is_called_back() -> None:
    future: Future[Any] = Future()
    assert refusal(lambda: writer(lambda _: future).run(lambda _: 1)) == "busy"
    assert not future.set_running_or_notify_cancel()  # the window would skip it


def test_work_that_begins_at_the_last_moment_is_waited_for() -> None:
    future: Future[Any] = Future()
    assert future.set_running_or_notify_cancel()
    threading.Timer(0.6, future.set_result, ["saved"]).start()
    began = time.monotonic()
    assert writer(lambda _: future).run(lambda _: "") == "saved"
    assert time.monotonic() - began > 0.5
