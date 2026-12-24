"""The Phone page and the server's way into the window, with a fake server: nothing listens.

The fake calls ``write`` and ``on_event`` from threads of its own, as the real one does.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLabel
from pytestqt.qtbot import QtBot

from mediasift.api import EXACT, JobContext, Library, MediaSiftError, MemberInfo
from mediasift.gui import i18n
from mediasift.gui.i18n import ar, strip_isolates
from mediasift.gui.main_window import HISTORY, OVERVIEW, PHONE, MainWindow, use_language
from mediasift.gui.phone import network, qr
from mediasift.gui.phone.bridge import LibraryWork
from mediasift.gui.phone.page import QUIET_ZONE
from mediasift.gui.phone.service import IDLE, STOPPED, match_note
from mediasift.gui.reasons import member_reason
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.rtl_support import latin_left, window_texts

WIFI = network.Address("192.168.1.20", "Wi-Fi", network.WIFI)
CABLE = network.Address("10.0.0.5", "Ethernet", network.CABLE)
T = TypeVar("T")


@dataclass(frozen=True)
class FakeCode:
    text: str
    link: str
    seconds: float


@dataclass(frozen=True)
class FakePhone:
    id: str
    name: str
    address: str
    paired_at: datetime


class FakeServer:
    def __init__(
        self,
        directory: Path,
        write: Callable[[LibraryWork], Future[Any]],
        *,
        host: str,
        language: str,
        reason: Callable[[MemberInfo], str] | None,
        note: Callable[[str, MemberInfo], str] | None,
        on_event: Callable[[str], None] | None,
    ) -> None:
        assert on_event is not None
        self.directory, self.write, self.host, self.reason = directory, write, host, reason
        self.note = note
        self.on_event: Callable[[str], None] = on_event
        self.languages = [language]
        self.running = False
        self.stops = 0
        self.idle_seconds = 0.0
        self.codes = 0
        self.current: FakeCode | None = None
        self.paired: list[FakePhone] = []
        self.fail: Exception | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:8765/"

    def start(self) -> None:
        if self.fail is not None:
            raise self.fail
        self.running = True

    def stop(self) -> None:
        self.stops += 1
        self.running = False
        self.current = None
        self.paired = []

    def new_code(self) -> FakeCode:
        self.codes += 1
        text = f"K7MP-4XQ{self.codes + 1}"
        link = f"{self.url}#{text.replace('-', '')}"
        self.current = FakeCode(text, link, 299.0)
        return self.current

    def code(self) -> FakeCode | None:
        return self.current

    def phones(self) -> tuple[FakePhone, ...]:
        return tuple(self.paired)

    def disconnect(self, phone_id: str) -> None:
        self.paired = [phone for phone in self.paired if phone.id != phone_id]

    def set_language(self, code: str) -> None:
        self.languages.append(code)

    # what a phone would do, on a thread of the server

    def pair(self, name: str = "iPhone") -> None:
        number = str(len(self.paired) + 1)
        when = datetime(2026, 5, 4, 12, 30, tzinfo=UTC)
        self.paired.append(FakePhone(number, name, "192.168.1.7", when))
        self.current = None
        on_a_thread(lambda: self.on_event("paired"))

    def ask(self, work: LibraryWork) -> Future[Any]:
        return on_a_thread(lambda: self.write(work))


def on_a_thread(call: Callable[[], T]) -> T:
    """``call`` made on a thread that is not the window's, as the server's calls are."""
    answer: list[T] = []
    thread = threading.Thread(target=lambda: answer.append(call()))
    thread.start()
    thread.join(10)
    assert answer
    return answer[0]


class Factory:
    def __init__(self) -> None:
        self.made: list[FakeServer] = []
        self.fail: Exception | None = None

    def __call__(self, directory: Path, write: Any, **options: Any) -> FakeServer:
        server = FakeServer(directory, write, **options)
        server.fail = self.fail
        self.made.append(server)
        return server

    @property
    def server(self) -> FakeServer:
        return self.made[-1]


@pytest.fixture
def factory() -> Factory:
    return Factory()


def open_window(
    qtbot: QtBot,
    worker: LibraryWorker,
    factory: Factory,
    addresses: tuple[network.Address, ...] = (WIFI,),
) -> MainWindow:
    window = MainWindow(worker)
    window.phone.factory = factory
    window.phone.find_addresses = lambda: list(addresses)
    qtbot.addWidget(window)
    window.show()
    window.refresh()
    qtbot.waitUntil(lambda: window.overview.snapshot is not None, timeout=WAIT_MS)
    return window


@pytest.fixture
def window(qtbot: QtBot, worker: LibraryWorker, factory: Factory) -> Iterator[MainWindow]:
    made = open_window(qtbot, worker, factory)
    yield made
    made.phone.shutdown()


def turn_on(window: MainWindow) -> None:
    window.show_page(PHONE)
    window.phone_page.on_button.click()


def shown(window: MainWindow, name: str) -> str:
    label = window.phone_page.findChild(QLabel, name)
    assert label is not None
    return strip_isolates(label.text()) if label.isVisibleTo(window.phone_page) else ""


def answered(qtbot: QtBot, future: Future[Any]) -> Future[Any]:
    qtbot.waitUntil(future.done, timeout=WAIT_MS)
    return future


class LongJob:
    """A job that keeps the library thread until let go."""

    def __init__(self, qtbot: QtBot, worker: LibraryWorker) -> None:
        self.started, self.release = threading.Event(), threading.Event()
        worker.submit("Long job", self._run)
        qtbot.waitUntil(self.started.is_set, timeout=WAIT_MS)

    def _run(self, _library: Library, _job: JobContext) -> None:
        self.started.set()
        assert self.release.wait(20)


# --- on and off ---


def test_the_page_stands_before_history_and_is_off(window: MainWindow, factory: Factory) -> None:
    names = [window.nav.item(row).text() for row in range(window.nav.count())]
    assert names[-2:] == ["Phone", "History"]
    window.show_page(PHONE)
    page = window.phone_page
    assert not window.phone.on and not factory.made
    assert page.off.isVisibleTo(page) and not page.on.isVisibleTo(page)
    assert "not encrypted" in shown(window, "phoneNetwork")
    assert "only look and decide" in shown(window, "phoneAbout")
    assert "Windows may ask once" in shown(window, "phoneFirewall")
    assert page.on_button.isEnabled() and not shown(window, "phoneNoNetwork")


def test_turning_on_shows_the_code_and_turning_off_ends_the_server(
    window: MainWindow, factory: Factory, library_dir: Path
) -> None:
    turn_on(window)
    server, page = factory.server, window.phone_page
    assert server.running and server.host == WIFI.ip and server.reason is member_reason
    assert server.note is match_note
    assert server.directory.resolve() == library_dir.resolve() and server.languages == ["en"]
    assert page.on.isVisibleTo(page) and not page.off.isVisibleTo(page)
    assert shown(window, "phoneUrl") == "http://192.168.1.20:8765/"
    assert shown(window, "phoneCode") == "K7MP-4XQ2"
    assert shown(window, "phoneTime") == "The code is good for 4:59 more."
    assert page.qr.isVisibleTo(page) and page.qr.text == "http://192.168.1.20:8765/#K7MP4XQ2"
    assert page.qr.matrix == qr.encode(page.qr.text)

    page.new_code_button.click()
    assert shown(window, "phoneCode") == "K7MP-4XQ3" and page.qr.text.endswith("4XQ3")

    page.off_button.click()
    assert not window.phone.on and server.stops == 1 and not server.running
    assert page.off.isVisibleTo(page) and not shown(window, "phoneNotice")
    page.on_button.click()  # on again: a new server
    assert len(factory.made) == 2 and factory.server.running


def test_the_network_is_chosen_when_there_is_more_than_one(
    qtbot: QtBot, worker: LibraryWorker, factory: Factory
) -> None:
    window = open_window(qtbot, worker, factory, (WIFI, CABLE))
    window.show_page(PHONE)
    box = window.phone_page.address_box
    assert box.isVisibleTo(window.phone_page) and box.count() == 2
    assert box.itemText(1) == "Ethernet: 10.0.0.5"
    box.setCurrentIndex(1)
    box.activated.emit(1)
    window.show_page(OVERVIEW)
    window.show_page(PHONE)  # read again: the choice stays
    assert box.currentIndex() == 1
    window.phone_page.on_button.click()
    assert factory.server.host == CABLE.ip
    window.close()


def test_it_never_listens_on_a_network_that_was_not_shown(
    qtbot: QtBot, worker: LibraryWorker, factory: Factory
) -> None:
    window = open_window(qtbot, worker, factory)
    window.show_page(PHONE)
    assert not window.phone_page.choice.isVisibleTo(window.phone_page)  # nothing to choose
    window.phone.find_addresses = lambda: [CABLE]  # the one shown is gone by the click
    window.phone_page.on_button.click()
    assert not factory.made and "network changed" in shown(window, "phoneError")
    window.phone_page.on_button.click()
    assert factory.server.host == CABLE.ip
    window.close()


def test_without_a_network_it_cannot_be_turned_on(
    qtbot: QtBot, worker: LibraryWorker, factory: Factory
) -> None:
    window = open_window(qtbot, worker, factory, ())
    turn_on(window)
    assert not window.phone_page.on_button.isEnabled() and not factory.made
    assert "not in a local network" in shown(window, "phoneNoNetwork")
    window.phone_page.turn_on()  # as if the network went between showing and clicking
    assert not factory.made
    window.close()


def test_a_server_that_cannot_listen_leaves_nothing_behind(
    window: MainWindow, factory: Factory
) -> None:
    factory.fail = MediaSiftError("no port is free")
    turn_on(window)
    assert not window.phone.on and factory.server.stops == 1
    assert shown(window, "phoneError") == "The phone page cannot be turned on: no port is free"
    assert factory.server.ask(lambda library: None).done()  # its bridge is closed
    factory.fail = None
    window.phone_page.on_button.click()
    assert window.phone.on and not shown(window, "phoneError")


def test_an_hour_without_a_phone_turns_it_off(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    factory.server.idle_seconds = 3599.0
    with qtbot.waitSignal(window.phone.ticked, timeout=WAIT_MS):
        pass
    assert window.phone.on
    factory.server.idle_seconds = 3600.0
    qtbot.waitUntil(lambda: not window.phone.on, timeout=WAIT_MS)
    assert window.phone.notice == IDLE and factory.server.stops == 1
    assert "turned itself off" in shown(window, "phoneNotice")


def test_a_server_that_stopped_by_itself_is_said(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    factory.server.running = False
    qtbot.waitUntil(lambda: not window.phone.on, timeout=WAIT_MS)
    assert window.phone.notice == STOPPED and "stopped working" in shown(window, "phoneNotice")


# --- phones ---


def test_a_paired_phone_is_listed_and_can_be_disconnected(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    server, page = factory.server, window.phone_page
    assert shown(window, "phonePhonesTitle") == "No phone yet."
    server.pair("<b>iPhone</b>")
    qtbot.waitUntil(lambda: not page.pairing.isVisibleTo(page), timeout=WAIT_MS)
    label = page.findChild(QLabel, "phoneName")
    assert label.textFormat() == Qt.TextFormat.PlainText  # the name is the phone's own words
    assert "<b>iPhone</b> at 192.168.1.7" in strip_isolates(label.text())
    assert page.another_button.text() == "Connect another phone"
    assert "connected" in shown(window, "phoneNoCode")

    page.another_button.click()
    assert page.pairing.isVisibleTo(page) and server.codes == 2
    page.disconnect_buttons[0].click()
    assert not server.paired and shown(window, "phonePhonesTitle") == "No phone yet."


def test_a_void_code_and_one_that_ran_out_are_told_apart(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    server, page = factory.server, window.phone_page
    server.current = None
    qtbot.waitUntil(lambda: page.no_code.isVisibleTo(page), timeout=WAIT_MS)
    assert shown(window, "phoneNoCode") == "The code has run out."
    assert page.another_button.text() == "New code"
    on_a_thread(lambda: server.on_event("code_void"))
    qtbot.waitUntil(lambda: "wrong tries" in shown(window, "phoneNoCode"), timeout=WAIT_MS)
    page.another_button.click()
    assert shown(window, "phoneCode") and not window.phone.code_void


# --- the window around it ---


def test_a_change_of_language_keeps_the_server(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    server = factory.server
    server.pair()
    qtbot.waitUntil(lambda: bool(window.phone_page.disconnect_buttons), timeout=WAIT_MS)
    old = window.phone_page
    try:
        window.set_language(i18n.ARABIC)
        page = window.phone_page
        assert page is not old and window.current_page == PHONE and factory.made == [server]
        assert server.running and server.languages == ["en", "ar"]
        assert page.on.isVisibleTo(page) and page.off_button.text() == ar.CATALOG["Turn off"]
        assert page.another_button.text() == ar.CATALOG["Connect another phone"]
        page.another_button.click()
        allowed = {"Wi-Fi", server.url, "192.168.1.7", "iPhone", "K7MP-4XQ3", "English"}
        left = {t: rest for t in window_texts(page) if (rest := latin_left(t, allowed))}
        assert not left
        qtbot.waitUntil(lambda: window.retired_pages == 0, timeout=WAIT_MS)
        server.pair()  # the old page is gone; its signals go nowhere
        qtbot.waitUntil(lambda: len(page.disconnect_buttons) == 2, timeout=WAIT_MS)
        page.off_button.click()
        assert server.stops == 1
    finally:
        use_language(i18n.ENGLISH)


def test_closing_the_window_stops_the_server_and_answers_what_waits(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    server = factory.server
    job = LongJob(qtbot, window.worker)
    ran: list[bool] = []
    future = server.ask(lambda library: ran.append(True))
    qtbot.wait(50)
    assert not future.done()
    threading.Timer(0.3, job.release.set).start()
    window.close()
    assert server.stops == 1 and future.done() and future.exception() is not None
    assert not ran
    late = server.ask(lambda library: ran.append(True))
    assert late.done() and late.exception() is not None and not ran


# --- the way into the library ---


def test_a_write_runs_on_the_library_thread_and_answers(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    threads: list[str] = []

    def work(library: Library) -> int:
        threads.append(threading.current_thread().name)
        return library.count_groups(EXACT).groups

    assert answered(qtbot, factory.server.ask(work)).result() == 5
    assert threads == ["mediasift-library"]

    def failing(library: Library) -> None:
        raise MediaSiftError("refused")

    with pytest.raises(MediaSiftError, match="refused"):
        answered(qtbot, factory.server.ask(failing)).result()


def test_a_cancelled_write_never_runs(qtbot: QtBot, window: MainWindow, factory: Factory) -> None:
    turn_on(window)
    ran: list[int] = []
    job = LongJob(qtbot, window.worker)
    first = factory.server.ask(lambda library: ran.append(1))
    second = factory.server.ask(lambda library: ran.append(2))
    qtbot.wait(50)  # both are queued behind the job
    assert first.cancel()
    job.release.set()
    answered(qtbot, second)
    assert ran == [2] and first.cancelled()


def test_turning_off_refuses_what_waits_and_waits_for_nothing(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    ran: list[int] = []
    job = LongJob(qtbot, window.worker)
    queued = factory.server.ask(lambda library: ran.append(1))
    qtbot.wait(50)
    unheard = factory.server.ask(lambda library: ran.append(2))  # not delivered yet
    before = time.monotonic()
    window.phone.turn_off()
    assert time.monotonic() - before < 5
    for future in (queued, unheard):
        assert future.done() and future.exception() is not None
    job.release.set()
    qtbot.waitUntil(lambda: not window.worker.busy, timeout=WAIT_MS)
    assert not ran


def test_a_write_that_started_is_not_refused(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    started, release = threading.Event(), threading.Event()

    def slow(library: Library) -> str:
        started.set()
        assert release.wait(20)
        return "saved"

    future = factory.server.ask(slow)
    qtbot.waitUntil(started.is_set, timeout=WAIT_MS)
    assert not future.cancel()
    window.phone.turn_off()
    assert not future.done()
    release.set()
    assert answered(qtbot, future).result() == "saved"


def test_a_library_that_is_not_open_refuses(qtbot: QtBot, library_dir: Path) -> None:
    factory = Factory()
    with Library.open(library_dir):  # busy: the window's worker cannot open it
        worker = LibraryWorker.for_path(library_dir)
        window = MainWindow(worker)
        window.phone.factory = factory
        window.phone.find_addresses = lambda: [WIFI]
        qtbot.addWidget(window)
        window.show()
        with qtbot.waitSignal(worker.open_failed, timeout=WAIT_MS):
            worker.start()
        turn_on(window)
        assert not window.phone_page.on_button.isEnabled() and not factory.made
        window.close()


def test_an_event_of_a_server_that_was_turned_off_is_ignored(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    old = factory.server
    window.phone_page.off_button.click()
    window.phone_page.on_button.click()
    on_a_thread(lambda: old.on_event("code_void"))
    qtbot.wait(100)
    assert not window.phone.code_void


# --- what the person at the PC sees ---


def review_of_a_group(qtbot: QtBot, window: MainWindow) -> Any:
    """The exact page with its second group selected, on the group's second file."""
    window.show_page(EXACT)
    review = window.reviews[EXACT]
    qtbot.waitUntil(
        lambda: review.tally is not None and review.groups.model.rowCount() == 5, timeout=WAIT_MS
    )
    review.next_group()
    review.compare.set_current(1)
    return review


def phone_removes_the_first_file(factory: Factory, group_id: int, file_id: int) -> Future[Any]:
    server = factory.server

    def work(library: Library) -> None:
        library.decide(group_id, file_id, "remove")
        server.on_event("decided")

    return server.ask(work)


def test_a_decision_of_the_phone_appears_without_moving_the_reader(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    review = review_of_a_group(qtbot, window)
    group = review.compare.group
    panes = list(review.compare.panes)
    other = review.groups.model.group_at(0)
    answered(qtbot, phone_removes_the_first_file(factory, group.id, group.members[0].file_id))
    answered(qtbot, phone_removes_the_first_file(factory, other.id, other.members[0].file_id))
    qtbot.waitUntil(lambda: review.tally.files == 2, timeout=WAIT_MS)
    qtbot.waitUntil(
        lambda: review.groups.model.group_at(0).members[0].decision == "remove", timeout=WAIT_MS
    )
    assert review.compare.group.members[0].decision == "remove"
    assert review.compare.panes == panes and review.compare.current_index == 1
    assert review.groups.current_group().id == group.id


def test_the_page_is_told_about_once_a_second(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    told: list[float] = []
    window.phone.decided.connect(lambda: told.append(time.monotonic()))
    server = factory.server
    for _ in range(20):
        on_a_thread(lambda: server.on_event("decided"))
    qtbot.waitUntil(lambda: len(told) == 2, timeout=WAIT_MS)
    qtbot.wait(1300)
    assert len(told) == 2 and told[1] - told[0] > 0.8


def test_a_preview_is_closed_when_the_phone_changes_a_decision(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    review = review_of_a_group(qtbot, window)
    group = review.compare.group
    review.keep_only()
    qtbot.waitUntil(lambda: review.can_apply(), timeout=WAIT_MS)
    other = review.groups.model.group_at(0)
    review.open_preview()
    qtbot.waitUntil(review.confirm_button.isEnabled, timeout=WAIT_MS)
    future = phone_removes_the_first_file(factory, other.id, other.members[0].file_id)
    qtbot.waitUntil(lambda: not review.panel.isVisibleTo(review), timeout=WAIT_MS)
    assert "preview was closed" in review.message.text()
    asked: list[str] = []
    review.confirm = lambda _parent, text: bool(asked.append(text))
    review.confirm_apply()  # the old plan is gone: nothing to confirm
    assert not asked and all(member.path.exists() for member in group.members)
    answered(qtbot, future)


def test_no_decision_arrives_while_the_person_is_asked_to_move_files(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    turn_on(window)
    review = review_of_a_group(qtbot, window)
    review.keep_only()
    qtbot.waitUntil(lambda: review.can_apply(), timeout=WAIT_MS)
    review.open_preview()
    qtbot.waitUntil(review.confirm_button.isEnabled, timeout=WAIT_MS)
    asked: list[Future[Any]] = []
    seen: list[int] = []

    def peek(library: Library) -> None:
        seen.append(len(library.history(10)))  # 1 once the files have moved

    def confirm(_parent: object, _text: str) -> bool:
        asked.append(factory.server.ask(peek))
        qtbot.wait(200)  # the dialog is open: time enough for it to run, were it let
        assert not asked[0].done()
        return True

    review.confirm = confirm
    with qtbot.waitSignal(review.applied, timeout=WAIT_MS):
        review.confirm_apply()
    assert review.confirm is confirm
    answered(qtbot, asked[0])
    assert seen == [1]  # it ran after the files had moved


def test_the_qr_code_is_dark_on_white_and_not_mirrored(
    qtbot: QtBot, window: MainWindow, factory: Factory
) -> None:
    dark = QPalette()
    dark.setColor(QPalette.ColorRole.Window, QColor("#101010"))
    dark.setColor(QPalette.ColorRole.WindowText, QColor("#f0f0f0"))
    before = QApplication.palette()
    try:
        QApplication.setPalette(dark)
        use_language(i18n.ARABIC)
        window.set_language(i18n.ARABIC)
        turn_on(window)
        view = window.phone_page.qr
        view.resize(view.sizeHint())
        image = view.grab().toImage()
        modules = len(view.matrix) + 2 * QUIET_ZONE
        side = image.width() // modules
        assert side >= 4
        for row in range(modules):
            for column in range(modules):
                y, x = row - QUIET_ZONE, column - QUIET_ZONE
                inside = 0 <= y < len(view.matrix) and 0 <= x < len(view.matrix)
                wanted = "#000000" if inside and view.matrix[y][x] else "#ffffff"
                got = image.pixelColor(column * side + side // 2, row * side + side // 2)
                assert got.name() == wanted, (row, column)
    finally:
        QApplication.setPalette(before)
        use_language(i18n.ENGLISH)


def test_history_still_opens(window: MainWindow) -> None:
    window.show_page(HISTORY)
    assert window.current_page == HISTORY
