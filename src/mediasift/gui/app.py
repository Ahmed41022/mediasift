"""The window as a program: one QApplication, one library, until it is closed.

``mediasift.gui.start`` calls it, and tells the user when even this module cannot be loaded.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QLocale, QMessageLogContext, QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QMessageBox

from mediasift import __version__
from mediasift.api import ExitCode, MediaSiftError
from mediasift.core.bundle import bundled
from mediasift.gui import i18n, start
from mediasift.gui.common import describe_error
from mediasift.gui.i18n import tr
from mediasift.gui.images import collecting_on_this_thread
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.worker import LibraryWorker

DESKTOP_FILE = "mediasift"
"""Name of the desktop file on Linux, by which a desktop finds the icon of the window."""


_NO_PLATFORM = (
    "Could not find the Qt platform plugin",
    "Could not load the Qt platform plugin",
)


def application(argv: Sequence[str] | None = None) -> QApplication:
    """The running QApplication, made once."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    heard = qInstallMessageHandler(_say_last_words)
    try:
        app = QApplication(list(argv) if argv is not None else sys.argv[:1])
    finally:
        qInstallMessageHandler(heard)
    app.setApplicationName("MediaSift")
    app.setOrganizationName("MediaSift")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(DESKTOP_FILE)
    _own_taskbar_button()
    return app


def _say_last_words(kind: QtMsgType, _context: QMessageLogContext, text: str | None) -> None:
    """Qt ends the program at once when it finds no way to show windows here, such as a missing
    library of the desktop on Linux. Say why first: there is no window to say it in.

    On Windows Qt opens a box of its own before its last words, also where nobody can close it.
    There is only one kind of platform there, so its first complaint is the end as well.
    """
    ended = sys.platform == "win32" and str(text).startswith(_NO_PLATFORM)
    if kind == QtMsgType.QtFatalMsg or ended:
        start.give_up(f"The window cannot be opened: {text}")
    elif text:
        print(text, file=sys.stderr)


def _own_taskbar_button() -> None:
    """Keep the window apart from other Python programs on the taskbar of Windows.

    The packaged program is one of its own already. An id there would even part it from its
    shortcuts, which know the program only by its file.
    """
    if sys.platform == "win32" and not bundled():
        with suppress(OSError, AttributeError):
            ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID("MediaSift.Window")


def system_language() -> str:
    """The language of the system's interface when the window has it, else English."""
    locale = QLocale.system()
    names = locale.uiLanguages() or [locale.name()]
    return i18n.match_language(names[0])


def run(
    library: str | Path | None = None,
    argv: Sequence[str] | None = None,
    *,
    language: str | None = None,
) -> int:
    """Open the window on ``library`` and return the exit code when it closes.

    ``language`` is a code such as ``ar`` or ``en``; None means the system's language.
    """
    app = application(argv)
    use_language(language or system_language())
    worker = LibraryWorker.for_path(library)
    window = MainWindow(worker)
    failure: list[int] = []

    def open_failed(error: object) -> None:
        code = error.exit_code if isinstance(error, MediaSiftError) else ExitCode.FAILURE
        failure.append(int(code))
        if isinstance(error, BaseException):
            QMessageBox.critical(
                window,
                "MediaSift",
                tr("The library cannot be opened: {reason}", reason=describe_error(error)),
            )
        window.close()

    worker.open_failed.connect(open_failed)
    window.show()
    worker.start()
    with collecting_on_this_thread():  # never on a decoding thread: see gui.images
        code = app.exec()
    worker.close()
    return failure[0] if failure else int(code)
