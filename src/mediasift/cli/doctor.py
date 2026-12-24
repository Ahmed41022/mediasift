"""``mediasift doctor``: what this installation can do, and what to do about the rest."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Mapping
from typing import Any

import click

from mediasift.api import ExitCode, Installation, PartInfo, installation_info
from mediasift.cli.common import Leaf, emit_json, env_of, finish, out, show

_INSTALLED = {"bundle": "a complete package", "package": "a Python package"}
_STATES = {"ready": "ready", "missing": "not there", "broken": "DOES NOT WORK"}


@click.command(cls=Leaf)
@click.option(
    "--window",
    "look_at_window",
    is_flag=True,
    help="Also look at every page of the window, unseen and with an empty library of its own.",
)
def doctor(look_at_window: bool) -> None:
    """Say what this installation can do and what is missing.

    Nothing is created or changed, and the library is not opened. The exit code is 0 when every
    part that is there works, and 1 when one does not.
    """
    # Loaded by name: the command line must not depend on the window's libraries.
    window = importlib.import_module("mediasift.gui.start")
    found = installation_info(env_of().library)
    parts = [*found.parts, window.window_part(), window.sound_part()]
    as_json = env_of().json
    if not as_json:  # before the window, which Qt may end without a word
        _print_installation(found, parts)

    def tell(looked: Mapping[str, Any] | None) -> None:
        if as_json:
            emit_json("doctor", _document(found, parts, looked))
        elif looked is not None:
            _print_window(looked)
        sys.stdout.flush()  # after a time-out the process is ended without the usual flush

    looked = window.check_window(tell) if look_at_window else None
    tell(looked)
    finish(int(ExitCode.OK if _all_well(parts, looked) else ExitCode.FAILURE))


def _all_well(parts: list[PartInfo], looked: Mapping[str, Any] | None) -> bool:
    return all(part.state != "broken" for part in parts) and (looked is None or looked["ok"])


def _document(
    found: Installation, parts: list[PartInfo], looked: Mapping[str, Any] | None
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "ok": _all_well(parts, looked),
        "version": found.version,
        "installed": found.installed,
        "python": found.python,
        "system": found.system,
        "library": {"path": show(found.library), "exists": found.library_exists},
        "parts": {
            part.name: {
                "state": part.state,
                "version": part.version,
                "detail": part.detail,
                "advice": part.advice,
            }
            for part in parts
        },
    }
    if looked is not None:
        document["window"] = dict(looked)
    return document


def _print_installation(found: Installation, parts: list[PartInfo]) -> None:
    out(f"MediaSift {found.version}, installed as {_INSTALLED[found.installed]}")
    out(f"Python {found.python} on {found.system}")
    out(f"Library: {show(found.library)}{'' if found.library_exists else ' (not made yet)'}")
    for part in parts:
        told = " ".join(text for text in (part.version, part.detail and f"({part.detail})") if text)
        out(f"  {part.title:<14} {_STATES[part.state]:<14} {told}".rstrip())
        if part.advice:
            out(f"{'':<17}{part.advice}")
    sys.stdout.flush()


def _print_window(looked: Mapping[str, Any]) -> None:
    pages: Mapping[str, list[str]] = looked.get("pages", {})
    seen = ", ".join(f"{len(names)} in {language!r}" for language, names in pages.items())
    out(f"Pages of the window that were opened: {seen or 'none'}")
    for failure in looked["failures"]:
        out(f"  FAILED: {failure}")
    for note in looked.get("notes", []):
        out(f"  note: {note}")
