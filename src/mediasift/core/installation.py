"""What this installation of MediaSift can do: the parts it uses and whether each one works.

Everything here only looks. Nothing is created, and the library is named but not opened.
"""

from __future__ import annotations

import importlib
import importlib.util
import platform
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from mediasift import __version__
from mediasift.core import bundle, ffmpeg
from mediasift.core.errors import ReaderError

READY = "ready"
MISSING = "missing"
"""Not installed. MediaSift works without it and leaves out what needs it."""
BROKEN = "broken"
"""It is there, or should be, and does not work."""

BUNDLE = "bundle"
PACKAGE = "package"

PIP_NAMES = {"heic": "pi-heif", "raw": "rawpy", "gui": "PySide6-Essentials"}
"""What pip calls the library of each extra. Advice names the library and not ``mediasift[heic]``:
MediaSift is not on PyPI, and whoever took that name there would be given to our users."""

INSTALL_AGAIN = "This copy of MediaSift is damaged. Install it again."


@dataclass(frozen=True, slots=True)
class PartInfo:
    """A part MediaSift uses. ``state`` is ready, missing or broken.

    ``detail`` says where it is or what is wrong, ``advice`` what to do about it.
    """

    name: str
    title: str
    state: str
    version: str | None = None
    detail: str = ""
    advice: str = ""


@dataclass(frozen=True, slots=True)
class Installation:
    """This copy of MediaSift. ``installed`` is bundle or package."""

    version: str
    installed: str
    python: str
    system: str
    library: Path
    library_exists: bool
    parts: tuple[PartInfo, ...]


def describe(library: Path, parts: Sequence[PartInfo]) -> Installation:
    """This copy, with ``library`` as the folder it would use."""
    return Installation(
        version=__version__,
        installed=BUNDLE if bundle.bundled() else PACKAGE,
        python=platform.python_version(),
        system=f"{platform.platform()} ({platform.machine()})",
        library=library,
        library_exists=library.is_dir(),
        parts=tuple(parts),
    )


def broken(name: str, title: str, problem: object) -> PartInfo:
    """A part that is there and does not work."""
    text = str(problem).strip()
    if isinstance(problem, BaseException):
        text = f"{type(problem).__name__}: {text}" if text else type(problem).__name__
    advice = INSTALL_AGAIN if bundle.bundled() else ""
    return PartInfo(name, title, BROKEN, detail=text, advice=advice)


def absent(name: str, title: str, extra: str) -> PartInfo:
    """A library that is not installed: pip gets it with ``extra``. The package holds them all,
    so there it is damage."""
    if bundle.bundled():
        return PartInfo(
            name, title, BROKEN, detail="it is missing from the package", advice=INSTALL_AGAIN
        )
    advice = f"pip install {PIP_NAMES[extra]}"
    return PartInfo(name, title, MISSING, detail="not installed", advice=advice)


def library_part(
    name: str,
    title: str,
    modules: Sequence[str],
    describe_library: Callable[[ModuleType], str] = lambda _library: "",
) -> PartInfo:
    """The first of ``modules`` that is installed, and whether it loads.

    ``name`` is also the name of the extra that installs it with pip.
    """
    installed = [module for module in modules if importlib.util.find_spec(module) is not None]
    if not installed:
        return absent(name, title, name)
    try:
        library = importlib.import_module(installed[0])
        detail = describe_library(library)
    except Exception as exc:  # noqa: BLE001 - whatever a damaged library raises is the answer
        return broken(name, title, exc)
    version = getattr(library, "__version__", None)
    text = ", ".join(entry for entry in (installed[0], detail) if entry)
    return PartInfo(name, title, READY, str(version) if version else None, text)


def tool_parts(ffmpeg_setting: str, ffprobe_setting: str) -> list[PartInfo]:
    """ffmpeg and ffprobe, as set in ``config.toml`` or else found on PATH, each started once."""
    ffmpeg.configure(ffmpeg_setting, ffprobe_setting)
    found = ffmpeg.tools()
    return [
        _tool_part("ffmpeg", found.ffmpeg, ffmpeg_setting),
        _tool_part("ffprobe", found.ffprobe, ffprobe_setting),
    ]


def _tool_part(name: str, path: Path | None, setting: str) -> PartInfo:
    if path is None and setting:
        advice = f"Correct [tools] {name} in config.toml, or remove it to look on PATH."
        return PartInfo(name, name, BROKEN, detail=f"not found at {setting}", advice=advice)
    if path is None:
        return PartInfo(name, name, MISSING, detail="not found on PATH", advice=_get_ffmpeg())
    try:
        return PartInfo(name, name, READY, ffmpeg.version(path), str(path))
    except ReaderError as exc:
        return PartInfo(
            name, name, BROKEN, detail=f"{path} does not work: {exc}", advice=_get_ffmpeg()
        )


def _get_ffmpeg() -> str:
    how = (
        "for example with: winget install Gyan.FFmpeg"
        if sys.platform == "win32"
        else "with the software manager of your system"
    )
    return f"Videos and sounds need FFmpeg. Install it {how}"
