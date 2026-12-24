"""The window with the real server, on 127.0.0.1 and a port of the system's choice.

A phone asks from a thread of its own while the window's events are handled here: a decision
needs the GUI thread on its way to the library.
"""

from __future__ import annotations

import contextlib
import http.client
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from typing import Any, TypeVar

import pytest
from pytestqt.qtbot import QtBot

from mediasift.api import EXACT, Library
from mediasift.gui import i18n
from mediasift.gui.main_window import PHONE, MainWindow, use_language
from mediasift.gui.phone import PhoneService, network
from mediasift.gui.worker import LibraryWorker
from mediasift.web import PhoneServer
from mediasift.web.server import Limits
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import stored
from tests.gui.test_phone import LongJob, open_window
from tests.web.support import Answer, Phone

LOOPBACK = network.Address("127.0.0.1", "Test", network.OTHER)
AT_ONCE = 2.0
"""Seconds turning off may keep the window waiting."""
T = TypeVar("T")


class Patient(PhoneServer):
    """Waits so long for the library that only a test ends the wait."""

    limits = Limits(saving=30.0)


class Impatient(PhoneServer):
    limits = Limits(saving=0.6)


def server_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("mediasift-phone")]


@pytest.fixture
def elsewhere() -> Iterator[ThreadPoolExecutor]:
    """Threads for what phones do."""
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="test-phone") as pool:
        yield pool


@pytest.fixture
def window(qtbot: QtBot, worker: LibraryWorker) -> Iterator[MainWindow]:
    made = open_window(qtbot, worker, partial(Patient, port=0), (LOOPBACK,))  # type: ignore[arg-type]
    yield made
    made.phone.shutdown()


def answer_of(qtbot: QtBot, asked: Future[T]) -> T:
    qtbot.waitUntil(asked.done, timeout=WAIT_MS)
    return asked.result()


def turn_on(window: MainWindow) -> None:
    window.show_page(PHONE)
    window.phone_page.on_button.click()
    assert window.phone.on, window.phone_page.error.text()
    assert window.phone.url.startswith("http://127.0.0.1:")


def pair(qtbot: QtBot, window: MainWindow, pool: ThreadPoolExecutor) -> Phone:
    code = window.phone.code()
    assert code is not None
    phone = Phone(window.phone.url.removeprefix("http://").rstrip("/"))
    answer = answer_of(qtbot, pool.submit(phone.post, "/api/pair", {"code": code.text}))
    assert answer.json == {"ok": True}, answer
    qtbot.waitUntil(lambda: len(window.phone_page.disconnect_buttons) == 1, timeout=WAIT_MS)
    return phone


def first_group(qtbot: QtBot, phone: Phone, pool: ThreadPoolExecutor) -> dict[str, Any]:
    answer = answer_of(qtbot, pool.submit(phone.get, "/api/groups?kind=exact"))
    assert answer.status == 200, answer
    group: dict[str, Any] = answer.json["groups"][0]
    return group


def keep(phone: Phone, group: dict[str, Any], index: int = 0) -> Callable[[], Answer]:
    """The request that keeps one file of the group and removes the others."""
    path = f"/api/groups/{group['id']}/decisions"
    return partial(phone.post, path, {"keep": group["members"][index]["id"]})


def decided(qtbot: QtBot, window: MainWindow, group_id: int) -> list[str | None]:
    return [m.decision for m in stored(qtbot, window.worker, group_id).members]


def queued_behind_the_job(qtbot: QtBot, window: MainWindow) -> None:
    qtbot.waitUntil(lambda: len(window.worker._pending) >= 2, timeout=WAIT_MS)


def test_the_real_server_is_the_default(worker: LibraryWorker) -> None:
    assert PhoneService(worker).factory is PhoneServer


def test_pair_and_decide_and_the_window_sees_it(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    assert window.phone.code() is None and server_threads()
    group = first_group(qtbot, phone, elsewhere)

    window.show_page(EXACT)
    review = window.reviews[EXACT]
    qtbot.waitUntil(lambda: review.compare.group is not None, timeout=WAIT_MS)
    assert review.compare.group is not None and review.compare.group.id == group["id"]

    answer = answer_of(qtbot, elsewhere.submit(keep(phone, group)))
    assert answer.status == 200, answer
    wanted = ["keep"] + ["remove"] * (len(group["members"]) - 1)
    assert sorted(map(str, decided(qtbot, window, group["id"]))) == sorted(wanted)
    qtbot.waitUntil(
        lambda: all(m.decision for m in review.compare.group.members),  # type: ignore[union-attr]
        timeout=WAIT_MS,
    )
    qtbot.waitUntil(
        lambda: review.tally is not None and review.tally.files == len(group["members"]) - 1,
        timeout=WAIT_MS,
    )


def test_a_decision_during_a_long_job_is_saved_when_the_job_ends_in_time(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    group = first_group(qtbot, phone, elsewhere)
    job = LongJob(qtbot, window.worker)
    asked = elsewhere.submit(keep(phone, group))
    queued_behind_the_job(qtbot, window)
    # reading never waits for the job
    assert answer_of(qtbot, elsewhere.submit(phone.get, "/api/state")).status == 200
    assert not asked.done()
    job.release.set()
    assert answer_of(qtbot, asked).status == 200
    assert "keep" in decided(qtbot, window, group["id"])


def test_a_decision_during_a_job_that_goes_on_is_busy_and_never_saved(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    window.phone.factory = partial(Impatient, port=0)  # type: ignore[assignment]
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    group = first_group(qtbot, phone, elsewhere)
    job = LongJob(qtbot, window.worker)
    answer = answer_of(qtbot, elsewhere.submit(keep(phone, group)))
    assert (answer.status, answer.error) == (503, "busy")
    job.release.set()
    assert decided(qtbot, window, group["id"]) == [None] * len(group["members"])


def turn_off_quickly(window: MainWindow) -> None:
    before = time.monotonic()
    window.phone_page.off_button.click()
    assert time.monotonic() - before < AT_ONCE
    assert not window.phone.on


def no_thread_is_left(qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not server_threads(), timeout=int(AT_ONCE * 1000))


def test_turning_off_while_a_decision_waits_is_quick_and_saves_nothing(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    group = first_group(qtbot, phone, elsewhere)
    job = LongJob(qtbot, window.worker)
    asked = elsewhere.submit(keep(phone, group))
    queued_behind_the_job(qtbot, window)
    turn_off_quickly(window)
    qtbot.waitUntil(asked.done, timeout=WAIT_MS)
    if asked.exception() is None:  # told "busy", or the connection just closed
        assert asked.result().status == 503
    else:
        assert isinstance(asked.exception(), OSError | http.client.HTTPException)
    no_thread_is_left(qtbot)
    job.release.set()
    assert decided(qtbot, window, group["id"]) == [None] * len(group["members"])


def test_turning_off_while_a_decision_is_written_does_not_wait_for_it(
    qtbot: QtBot,
    window: MainWindow,
    elsewhere: ThreadPoolExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    group = first_group(qtbot, phone, elsewhere)
    started, release = threading.Event(), threading.Event()
    write = Library.decide_many

    def slow(self: Library, *args: Any, **kwargs: Any) -> Any:
        started.set()
        assert release.wait(20)
        return write(self, *args, **kwargs)

    monkeypatch.setattr(Library, "decide_many", slow)
    asked = elsewhere.submit(keep(phone, group))
    qtbot.waitUntil(started.is_set, timeout=WAIT_MS)
    turn_off_quickly(window)
    no_thread_is_left(qtbot)
    release.set()
    qtbot.waitUntil(asked.done, timeout=WAIT_MS)
    # it had begun, so it is saved; the phone was never told that it was not
    assert asked.exception() is not None
    assert "keep" in decided(qtbot, window, group["id"])


def test_turning_off_with_connections_that_say_nothing_is_quick(
    qtbot: QtBot, window: MainWindow
) -> None:
    turn_on(window)
    host, port = window.phone.url.removeprefix("http://").rstrip("/").split(":")
    with contextlib.ExitStack() as stack:
        for _ in range(6):
            made = stack.enter_context(socket.create_connection((host, int(port)), timeout=10))
            made.sendall(b"GET / HTTP/1.1\r\n")
        qtbot.waitUntil(lambda: len(server_threads()) >= 8, timeout=WAIT_MS)
        turn_off_quickly(window)
        no_thread_is_left(qtbot)


def test_closing_the_window_with_a_phone_connected_leaves_nothing(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    window.close()
    assert not window.phone.on
    no_thread_is_left(qtbot)
    with pytest.raises(OSError):
        phone.get("/api/state")


def test_a_change_of_language_keeps_the_phone_and_changes_its_page(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    ask_done: list[object] = []
    window.worker.submit(
        "Suggest",
        lambda library, job: library.suggest(EXACT, job),
        on_done=ask_done.append,
    )
    qtbot.waitUntil(lambda: bool(ask_done), timeout=WAIT_MS)
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    url = window.phone.url

    def reasons() -> str:
        return " ".join(m["reason"] or "" for m in first_group(qtbot, phone, elsewhere)["members"])

    def page() -> bytes:
        return answer_of(qtbot, elsewhere.submit(phone.get, "/")).body

    assert b'<html lang="en" dir="ltr">' in page()
    assert "kept" in reasons()
    try:
        window.set_language(i18n.ARABIC)
        assert window.phone.url == url
        assert b'<html lang="ar" dir="rtl">' in page()
        assert "kept" not in reasons() and any("\u0600" <= c <= "\u06ff" for c in reasons())
        qtbot.waitUntil(lambda: len(window.phone_page.disconnect_buttons) == 1, timeout=WAIT_MS)
        window.phone_page.off_button.click()
        no_thread_is_left(qtbot)
    finally:
        use_language(i18n.ENGLISH)


def test_undo_on_the_pc_does_not_overwrite_a_later_decision_of_the_phone(
    qtbot: QtBot, window: MainWindow, elsewhere: ThreadPoolExecutor
) -> None:
    turn_on(window)
    phone = pair(qtbot, window, elsewhere)
    window.show_page(EXACT)
    review = window.reviews[EXACT]
    qtbot.waitUntil(lambda: review.compare.group is not None, timeout=WAIT_MS)
    review.keep_only()
    qtbot.waitUntil(lambda: review.idle and review.can_undo, timeout=WAIT_MS)

    group = first_group(qtbot, phone, elsewhere)
    path = f"/api/groups/{group['id']}/decisions"
    choices = {str(member["id"]): "undecided" for member in group["members"]}
    answer = answer_of(qtbot, elsewhere.submit(phone.post, path, {"choices": choices}))
    assert answer.status == 200, answer

    review.undo()
    qtbot.waitUntil(lambda: review.idle, timeout=WAIT_MS)
    assert decided(qtbot, window, group["id"]) == ["undecided"] * len(group["members"])
    assert "changed since" in review.message.text() and not review.can_undo
