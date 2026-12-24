"""Start the window: ``mediasift-window``, ``python -m mediasift.gui`` or ``mediasift gui``.

Nothing here needs Qt when it is imported. A program without a console has nobody to print a
traceback for, so whatever goes wrong on the way to the window is said in a message box, by
Qt or, when Qt is what does not work, by the system.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import NoReturn

from mediasift import __version__
from mediasift.api import ExitCode, PartInfo
from mediasift.core import bundle, installation
from mediasift.core.bundle import child_environment
from mediasift.gui import i18n, sound

log = logging.getLogger(__name__)

TITLE = "MediaSift"
PROGRAM = "mediasift-window"
_UNSEEN = ("offscreen", "minimal")
"""Qt platforms without a screen."""
_Report = Callable[[Mapping[str, object]], None]
_checking: _Report | None = None
"""While the window is only checked, by a program that waits for it: what takes the result."""


# --------------------------------------------------------------------------- the program


def main() -> None:
    """The program ``mediasift-window``."""
    bundle.prepare()
    sys.exit(start(sys.argv[1:]))


def start(arguments: Sequence[str]) -> int:
    """Open the window, or check it with ``--check``. Returns the exit code."""
    try:
        chosen = _parser().parse_args(arguments)
    except _WrongUse as exc:
        tell(str(exc))
        return int(ExitCode.USAGE)
    # Without a handler Python would print each error with its traceback, before what is said to
    # the user. The log file gets them as soon as there is one.
    logging.getLogger("mediasift").addHandler(logging.NullHandler())
    if chosen.check is not None:
        return check_into(chosen.check)
    write_errors_to_log()
    try:
        return open_window(chosen.library, chosen.language)
    except Exception as exc:
        log.exception("the window could not be opened")
        tell(why_no_window(exc))
        return int(ExitCode.FAILURE)


def open_window(library: str | None, language: str | None) -> int:
    """Run the window until it is closed. Raises what keeps it from opening."""
    problem = no_screen()
    if problem is not None:
        raise NoScreen(problem)
    # Loaded here and by name: without PySide6 this module must still be able to say so.
    app = importlib.import_module("mediasift.gui.app")
    return int(app.run(library, language=language))


class _WrongUse(Exception):
    """The arguments cannot be understood."""


class _Parser(argparse.ArgumentParser):
    """Says what it has to say in a message box, where a program without a console is heard."""

    def error(self, message: str) -> NoReturn:
        raise _WrongUse(f"{message}\n\n{self.format_usage()}")

    def print_help(self, file: object = None) -> None:
        tell(self.format_help(), error=False)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROGRAM, description="Open the window of MediaSift.")
    parser.add_argument("--library", metavar="PATH", help="folder of the library")
    parser.add_argument("--language", choices=i18n.languages(), help="language of the window")
    parser.add_argument(
        "--check",
        metavar="FILE",
        type=Path,
        help="look at every page of the window without showing it, write what was found to FILE "
        "as JSON, and end",
    )
    return parser


# --------------------------------------------------------------------------- why it does not open


class NoScreen(Exception):
    """There is no screen to open a window on."""


def no_screen() -> str | None:
    """Why no window can be shown; None when one can. Qt would end the program without a word."""
    if sys.platform in ("win32", "darwin") or os.environ.get("QT_QPA_PLATFORM"):
        return None
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return None
    return "there is no screen here (neither DISPLAY nor WAYLAND_DISPLAY is set)"


def pyside_missing() -> bool:
    return importlib.util.find_spec("PySide6") is None


def why_no_window(problem: BaseException) -> str:
    """Why the window does not open and what to do, for people.

    Only when PySide6 is really not there is installing it the right advice.
    """
    if isinstance(problem, ImportError) and pyside_missing() and not bundle.bundled():
        return (
            "The window needs PySide6, which is not installed.\n"
            f"Install it with: pip install {installation.PIP_NAMES['gui']}"
        )
    reason = str(problem) or type(problem).__name__
    text = f"The window cannot be opened: {reason}"
    if isinstance(problem, ImportError):
        text += "\n" + _advice_for_import(problem)
    return text


def _advice_for_import(problem: ImportError) -> str:
    """A library of the system that is not there, or a damaged copy of ours."""
    if ".so" in str(problem) and "cannot open shared object file" in str(problem):
        return "Install the package of your system that has this library."
    if bundle.bundled():
        return installation.INSTALL_AGAIN
    return "A part of MediaSift or of PySide6 is damaged or too old. Install them again."


# --------------------------------------------------------------------------- telling the user


def tell(text: str, *, error: bool = True) -> None:
    """Say ``text`` where it is seen: on the error output and in a message box."""
    print(f"{TITLE}: {text}", file=sys.stderr, flush=True)
    if not _nobody_looks() and not _qt_box(text, error=error):
        _system_box(text, error=error)


def tell_without_qt(text: str, *, error: bool = True) -> None:
    """As ``tell``, when Qt is what does not work."""
    print(f"{TITLE}: {text}", file=sys.stderr, flush=True)
    if not _nobody_looks():
        _system_box(text, error=error)


def give_up(text: str, end: Callable[[int], object] = os._exit) -> None:
    """Say ``text`` and end the process at once, for when Qt is about to do so without us."""
    report = _checking
    tell_without_qt(text)
    try:
        if report is not None:
            report({"ok": False, "failures": [text]})
    finally:
        end(int(ExitCode.FAILURE))


def _nobody_looks() -> bool:
    """True without a screen, or in a check: a message box would wait for ever."""
    unseen = os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] in _UNSEEN
    return unseen or _checking is not None or no_screen() is not None


def _qt_box(text: str, *, error: bool) -> bool:
    """A message box of the window's own kind; False when Qt does not work."""
    try:
        application = importlib.import_module("mediasift.gui.app").application
        widgets = importlib.import_module("PySide6.QtWidgets")
        application()
        box = widgets.QMessageBox
        (box.critical if error else box.information)(None, TITLE, text)
    except Exception:  # what is told is often that Qt does not load
        log.debug("Qt cannot show a message", exc_info=True)
        return False
    return True


def _system_box(text: str, *, error: bool) -> None:
    if sys.platform == "win32":
        import ctypes

        icon = 0x10 if error else 0x40  # MB_ICONERROR, MB_ICONINFORMATION
        ctypes.WinDLL("user32").MessageBoxW(None, text, TITLE, icon)
        return
    kind = "error" if error else "info"
    for command in (
        ["zenity", f"--{kind}", "--no-markup", f"--title={TITLE}", f"--text={text}"],
        ["kdialog", f"--title={TITLE}", "--error" if error else "--msgbox", text],
        ["notify-send", TITLE, text],
    ):
        program = shutil.which(command[0])
        if program is None:
            continue
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                [program, *command[1:]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=child_environment(),
                check=True,
            )
            return


def write_errors_to_log() -> None:
    """Put errors nobody catches, on any thread, into the log file as well.

    Python prints them, which is lost without a console. The window goes on after an error in
    an answer to a click, and the log is then the only place that knows.
    """
    printed, printed_of_thread = sys.excepthook, threading.excepthook

    def heard(
        kind: type[BaseException], value: BaseException, traceback: TracebackType | None
    ) -> None:
        if not issubclass(kind, KeyboardInterrupt):
            log.error("an error nobody expected", exc_info=(kind, value, traceback))
        printed(kind, value, traceback)

    def heard_of_thread(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            log.error(
                "an error nobody expected, on a thread",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
        printed_of_thread(args)

    sys.excepthook, threading.excepthook = heard, heard_of_thread


# --------------------------------------------------------------------------- the check


def check_into(file: Path) -> int:
    """Check the window and write the result to ``file`` as JSON, whatever happens."""

    def write(result: Mapping[str, object]) -> None:
        document = {"schema": "mediasift/1", "command": "check", "version": __version__, **result}
        text = json.dumps(document, ensure_ascii=False, indent=2)
        file.write_text(text, encoding="utf-8")

    result = check_window(write)
    write(result)
    return int(ExitCode.OK if result["ok"] else ExitCode.FAILURE)


def check_window(on_time_out: _Report) -> Mapping[str, object]:
    """What ``gui.check.check_window`` found, or why it could not even begin."""
    global _checking
    _checking = on_time_out
    try:
        check = importlib.import_module("mediasift.gui.check")
        result: Mapping[str, object] = check.check_window(on_time_out)
    except Exception as exc:
        log.exception("the window could not be checked")
        return {"ok": False, "failures": [why_no_window(exc)]}
    finally:
        _checking = None
    return result


# --------------------------------------------------------------------------- for ``doctor``


def window_part() -> PartInfo:
    """Whether the window's code and its Qt load."""
    name, title = "window", "Window"
    if pyside_missing():
        return installation.absent(name, title, "gui")
    try:
        importlib.import_module("mediasift.gui.app")
        core = importlib.import_module("PySide6.QtCore")
        package = importlib.import_module("PySide6")
    except Exception as exc:  # noqa: BLE001 - whatever a damaged library raises is the answer
        return installation.broken(name, title, exc)
    detail = f"PySide6 {package.__version__}"
    return PartInfo(name, title, installation.READY, f"Qt {core.qVersion()}", detail)


def sound_part() -> PartInfo:
    """How sound is played here. No device is opened."""
    name, title = "sound", "Playing sound"
    how = sound.how_played()
    if how is not None:
        return PartInfo(name, title, installation.READY, detail=how)
    if sys.platform == "win32":
        return PartInfo(name, title, installation.MISSING, detail="no sound device was found")
    return PartInfo(
        name,
        title,
        installation.MISSING,
        detail=f"none of {sound.PROGRAM_NAMES} was found",
        advice="Install one of them with the software manager of your system.",
    )
