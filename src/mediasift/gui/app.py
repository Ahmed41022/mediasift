"""Start the window: ``mediasift gui`` or ``python -m mediasift.gui``."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication, QMessageBox

from mediasift.api import ExitCode, MediaSiftError
from mediasift.gui import i18n
from mediasift.gui.common import describe_error
from mediasift.gui.i18n import tr
from mediasift.gui.images import collecting_on_this_thread
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.worker import LibraryWorker


def application(argv: Sequence[str] | None = None) -> QApplication:
    """The running QApplication, made once."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    app = QApplication(list(argv) if argv is not None else sys.argv[:1])
    app.setApplicationName("MediaSift")
    app.setOrganizationName("MediaSift")
    return app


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


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()
