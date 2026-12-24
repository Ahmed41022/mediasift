"""Running as a packaged program, and the clean environment of the programs it starts.

A package made with PyInstaller brings its own Python, Qt and other libraries. Its start-up code
changes the environment so that the program finds them, and every program it starts inherits
that: on Linux ``LD_LIBRARY_PATH`` points into the package, on Windows the folder in which DLLs
are looked for first, and ``PATH``. The system's ffmpeg or sound player would then load our
libraries instead of its own and may fail in ways nobody can explain.

So there are two steps, both here and nowhere else:

- ``prepare`` is called first by both programs. It takes back what only the start-up needed, for
  this process and with it for anything that Qt or a library starts by itself.
- ``child_environment`` is the ``env`` of every ``subprocess`` call in MediaSift
  (``tests/test_architecture.py`` finds a call without it).

Outside a package both leave everything as it is.
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Mapping
from pathlib import Path

LIBRARY_PATH = "LD_LIBRARY_PATH"
_SAVED = "_ORIG"
"""What the start-up code adds to the name of a variable to keep its first value."""
_OURS = ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH")
"""Set by the start-up code to folders of the package. A Qt program of the system that finds them
loads our plugins into its own Qt."""
_PRIVATE = ("_PYI_", "PYSIDE6_OPTION_")
"""How the names of the start-up code's own notes begin, and of those PySide6 leaves for itself
when it is loaded."""


def folder() -> Path | None:
    """The folder with the libraries and data of the package; None when not packaged."""
    inside = getattr(sys, "_MEIPASS", None)
    return Path(inside) if getattr(sys, "frozen", False) and inside else None


def bundled() -> bool:
    """True in the packaged program, False when installed as a Python package."""
    return folder() is not None


def prepare() -> None:
    """The first thing a program of MediaSift does. Safe to call again."""
    _open_streams()
    _leave_no_trace()


def _open_streams() -> None:
    """Give a program without a console somewhere to write.

    Its streams are None, and whatever prints a warning or asks for ``isatty`` would crash. What
    has to be seen goes to the log file or into a message box, never only to a stream.
    """
    for name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, name) is None:
            # Open until the program ends, as the stream it stands in for would be.
            nowhere = Path(os.devnull).open(mode, encoding="utf-8", errors="replace")  # noqa: SIM115
            setattr(sys, name, nowhere)


def _leave_no_trace() -> None:
    """Take back what the start-up code of the package changed.

    The libraries it was needed for are found by then, or lie beside the module that needs them.
    ``PATH`` stays for this process, as Qt looks there for the libraries of its plugins.
    """
    inside = folder()
    if inside is None:
        return
    clean = _cleaned(os.environ, inside)
    for name in set(os.environ) - set(clean):
        del os.environ[name]
    if LIBRARY_PATH in clean:
        os.environ[LIBRARY_PATH] = clean[LIBRARY_PATH]
    _forget_dll_folder()


def child_environment() -> dict[str, str]:
    """The environment for a program that is not part of MediaSift."""
    inside = folder()
    if inside is None:
        return dict(os.environ)
    clean = _cleaned(os.environ, inside)
    for name in clean:
        if name.upper() == "PATH":
            clean[name] = _without(clean[name], inside)
    return clean


def _cleaned(environment: Mapping[str, str], inside: Path) -> dict[str, str]:
    """``environment`` as it was before the start-up code, except for ``PATH``."""
    clean = {name: value for name, value in environment.items() if not name.startswith(_PRIVATE)}
    for name in _OURS:
        if name in clean and not _without(clean[name], inside):
            del clean[name]
    before = clean.pop(LIBRARY_PATH + _SAVED, None)
    if before is None:  # nothing was kept: only what we added has to go
        before = _without(clean.get(LIBRARY_PATH, ""), inside)
    if before:
        clean[LIBRARY_PATH] = before
    else:
        clean.pop(LIBRARY_PATH, None)
    return clean


def _without(folders: str, inside: Path) -> str:
    """A list of folders without those in the package. Empty entries are kept: they count."""
    root = os.path.normcase(os.path.normpath(inside))
    kept = []
    for entry in folders.split(os.pathsep):
        place = os.path.normcase(os.path.normpath(entry)) if entry else ""
        if place != root and not place.startswith(root + os.sep):
            kept.append(entry)
    return os.pathsep.join(kept)


def _forget_dll_folder() -> None:
    """Undo ``SetDllDirectoryW`` of the start-up code, which programs we start would inherit.

    An empty text instead of none also keeps Windows from looking for DLLs in the current
    folder, which can be any folder of media files.
    """
    if sys.platform == "win32":
        ctypes.WinDLL("kernel32").SetDllDirectoryW("")
