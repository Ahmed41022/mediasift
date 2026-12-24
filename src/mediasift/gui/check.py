"""Open the real window on an empty library and look at every page of it, unseen.

A package can miss a file without anybody noticing before a user opens the page that needs it.
So this visits every page in every language, asks a phone server on 127.0.0.1 for its page, and
closes the window. ``mediasift doctor --window`` and ``mediasift-window --check FILE`` do it on
a user's computer and in the smoke test of every package.

The library is a new one in a temporary folder: the user's own is not touched. The window is
never shown on the screen, but Qt's real platform plugin runs. No sound device is opened.
"""

from __future__ import annotations

import http.client
import logging
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any

from PySide6.QtCore import (
    QEvent,
    QLibraryInfo,
    QMessageLogContext,
    Qt,
    QtMsgType,
    qInstallMessageHandler,
    qVersion,
)
from PySide6.QtWidgets import QApplication

from mediasift.api import JobContext, Library
from mediasift.gui import i18n, start
from mediasift.gui.app import application
from mediasift.gui.main_window import PHONE, MainWindow, use_language
from mediasift.gui.worker import LibraryWorker
from mediasift.web.routes import PAGE

TIME_LIMIT = 120.0
"""Seconds for the whole check, which takes about three. A slow machine of a CI gets no more."""
STEP_LIMIT = 40.0
"""Seconds for one step, so that the page that hangs is named and not only the whole check."""
NOTES_KEPT = 20
_OFFSCREEN_CHATTER = "propagateSizeHints"
"""Said by Qt's offscreen platform again and again; it means nothing."""

Result = Mapping[str, object]


class CheckFailed(Exception):
    """A step did not do what it should."""


class _Findings:
    """What went wrong, each with the place the check had come to."""

    def __init__(self) -> None:
        self.place = "start"
        self.failures: list[str] = []
        self.notes: list[str] = []
        self.visited: dict[str, list[str]] = {}

    def failed(self, problem: object) -> None:
        text = str(problem)
        if isinstance(problem, BaseException) and not isinstance(problem, CheckFailed):
            text = f"{type(problem).__name__}: {problem}"
        line = f"{self.place}: {text}"
        if line not in self.failures:
            self.failures.append(line)

    def noted(self, text: str) -> None:
        line = f"{self.place}: {text}"
        if len(self.notes) < NOTES_KEPT and line not in self.notes:
            self.notes.append(line)

    @contextmanager
    def at(self, place: str) -> Iterator[None]:
        """Name the place, and turn an exception there into a failure of it."""
        self.place = place
        try:
            yield
        except Exception as exc:  # noqa: BLE001 - the check goes on and reports everything
            self.failed(exc)

    def result(self, seconds: float) -> dict[str, object]:
        app = QApplication.instance()
        return {
            "ok": not self.failures,
            "failures": list(self.failures),
            "notes": list(self.notes),
            "pages": {language: list(pages) for language, pages in self.visited.items()},
            "qt": qVersion(),
            "platform": app.platformName() if isinstance(app, QApplication) else "",
            "seconds": round(seconds, 1),
        }


def check_window(
    on_time_out: Callable[[Result], None],
    *,
    limit: float = TIME_LIMIT,
    end: Callable[[int], object] = os._exit,
) -> dict[str, object]:
    """Look at every page in every language. ``ok`` in the result is True when all is well.

    When it takes longer than ``limit`` seconds, ``on_time_out`` is given what was found so far
    and the process is ended with code 1: a window that hangs cannot be asked to stop.
    """
    began = time.monotonic()
    findings = _Findings()

    def too_long() -> None:
        findings.failed(f"the check was not over after {limit:g} seconds")
        try:
            on_time_out(findings.result(time.monotonic() - began))
        finally:
            end(1)

    watch = threading.Timer(limit, too_long)
    watch.daemon = True
    watch.start()
    language = i18n.language()
    try:
        with _errors_heard(findings), findings.at("start"):
            _look(findings)
    finally:
        watch.cancel()
        if QApplication.instance() is not None:
            use_language(language)
    return findings.result(time.monotonic() - began)


def _look(findings: _Findings) -> None:
    problem = start.no_screen()
    if problem is not None:  # a server or a container: everything but the screen can be checked
        findings.noted(f"{problem}; checked with Qt's offscreen platform")
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    application()
    # Windows may keep a file open for a moment, such as a virus scanner looking at it.
    with tempfile.TemporaryDirectory(prefix="mediasift-check-", ignore_cleanup_errors=True) as tmp:
        use_language(i18n.ENGLISH)
        worker = LibraryWorker.for_path(Path(tmp) / "library")
        window = MainWindow(worker)
        # Every part of Qt runs as it does for a window on the screen; it is only not put there.
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        try:
            window.show()
            _open(worker)
            for language in i18n.languages():
                _look_at_pages(window, language, findings)
        except Exception as exc:  # noqa: BLE001 - said here, where the place is still right
            findings.failed(exc)
        finally:
            findings.place = "closing the window"
            window.close()
            if not worker.close():
                findings.failed("the library was not closed")
            window.deleteLater()
            QApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))


def _open(worker: LibraryWorker) -> None:
    problems: list[object] = []
    worker.open_failed.connect(problems.append)
    worker.start()
    _wait(lambda: worker.directory is not None or bool(problems), "opening an empty library")
    if problems:
        raise CheckFailed(f"an empty library cannot be opened: {problems[0]}")


def _look_at_pages(window: MainWindow, language: str, findings: _Findings) -> None:
    findings.visited[language] = []
    with findings.at(f"changing to {language!r}"):
        window.set_language(language)
        _settle(window.worker)
        _expect_direction(language)
    for page in window.pages:
        with findings.at(f"page {page!r} in {language!r}"):
            window.show_page(page)
            _settle(window.worker)
            if window.grab().isNull():
                raise CheckFailed("nothing was drawn")
            if window.banner.isVisibleTo(window):
                message = window.banner.text.text()
                window.banner.hide()
                raise CheckFailed(message)
            findings.visited[language].append(page)
    with findings.at(f"the phone's page in {language!r}"):
        window.show_page(PHONE)
        _ask_phone_server(window, language)


def _expect_direction(language: str) -> None:
    wanted = i18n.is_right_to_left(language)
    if (QApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft) != wanted:
        raise CheckFailed("the window is laid out in the wrong direction")
    if language == i18n.ENGLISH:
        return
    folder = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    if not (folder / f"qtbase_{language}.qm").is_file():
        raise CheckFailed(f"Qt's own translation is missing: qtbase_{language}.qm")


def _ask_phone_server(window: MainWindow, language: str) -> None:
    """Turn the phone page on for this computer only, get every file of it, turn it off."""
    window.phone.turn_on("127.0.0.1")
    try:
        address = window.phone.url.removeprefix("http://").rstrip("/")
        for path in PAGE:
            _get(address, path, language)
    finally:
        window.phone.turn_off()


def _get(address: str, path: str, language: str) -> None:
    connection = http.client.HTTPConnection(address, timeout=STEP_LIMIT)
    try:
        connection.request("GET", path)
        answer = connection.getresponse()
        body = answer.read()
    finally:
        connection.close()
    if answer.status != http.HTTPStatus.OK or not body:
        raise CheckFailed(f"{path} was answered with {answer.status} and {len(body)} bytes")
    if path == "/" and f'lang="{language}"'.encode() not in body:
        raise CheckFailed("the phone's page is in the wrong language")


# --------------------------------------------------------------------------- waiting


def _nothing(_library: Library, _job: JobContext) -> None:
    """Work that does nothing: its answer comes after that of all work submitted before."""


def _settle(worker: LibraryWorker) -> None:
    """Wait until the library has answered what the page asked, and what those answers asked."""
    for _ in range(3):
        answers: list[object] = []
        worker.submit(
            "check", _nothing, on_done=answers.append, on_error=answers.append, quiet=True
        )
        _wait(lambda waiting=answers: bool(waiting), "the answer of the library")  # type: ignore[misc]


def _wait(done: Callable[[], bool], what: str) -> None:
    until = time.monotonic() + STEP_LIMIT
    while not done():
        if time.monotonic() > until:
            raise CheckFailed(f"{what} took more than {STEP_LIMIT:g} seconds")
        QApplication.processEvents()
        time.sleep(0.002)
    QApplication.processEvents()


# --------------------------------------------------------------------------- hearing errors


class _LogToFindings(logging.Handler):
    """Errors in the log are failures: some are caught and logged where nobody looks."""

    def __init__(self, findings: _Findings) -> None:
        super().__init__(logging.WARNING)
        self._findings = findings

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            text += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
        if record.levelno >= logging.ERROR:
            self._findings.failed(text)
        else:
            self._findings.noted(text)


@contextmanager
def _errors_heard(findings: _Findings) -> Iterator[None]:
    """While the check runs, an error anywhere counts: in an answer to Qt (which only prints
    it), on a thread, in the log, or in Qt itself."""

    def heard(
        _kind: type[BaseException], value: BaseException, _traceback: TracebackType | None
    ) -> None:
        findings.failed(value)

    def heard_of_thread(args: threading.ExceptHookArgs) -> None:
        findings.failed(args.exc_value or args.exc_type.__name__)

    def heard_of_qt(kind: QtMsgType, _context: QMessageLogContext, text: str | None) -> None:
        if kind in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            findings.failed(f"Qt: {text}")
        elif kind is not QtMsgType.QtDebugMsg and _OFFSCREEN_CHATTER not in str(text):
            findings.noted(f"Qt: {text}")

    log, handler = logging.getLogger("mediasift"), _LogToFindings(findings)
    before: tuple[Any, Any] = (sys.excepthook, threading.excepthook)
    sys.excepthook, threading.excepthook = heard, heard_of_thread
    qt_before = qInstallMessageHandler(heard_of_qt)
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)
        qInstallMessageHandler(qt_before)
        sys.excepthook, threading.excepthook = before
