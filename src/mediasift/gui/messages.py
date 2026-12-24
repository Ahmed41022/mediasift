"""The library's messages in the window's language.

The library says what went wrong in English sentences, for the command line and the log. The
window knows the sentences a person can meet and says them in its own language, with the names
and paths they hold kept as they are. A sentence it does not know is said to be of its kind (a
damaged setting, a refusal for safety), followed by the library's own words.
"""

from __future__ import annotations

import errno
import re

from mediasift.core.errors import (
    ActionError,
    ConfigError,
    FileChanged,
    LibraryBusy,
    LibraryError,
    MediaSiftError,
    MigrationError,
    SafetyError,
    SchemaTooNew,
)
from mediasift.gui.i18n import ENGLISH, language, mark, tr, tr_marked

_FULL = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}

# Each pattern is a whole message of the library; its named parts are put into the translation.
# A part named ``reason`` is a message itself and is translated too.
_KNOWN: tuple[tuple[str, str], ...] = (
    # the library itself
    (
        r"another process(?: \(process \d+\))? is using the library (?P<path>.+)",
        mark("Another program is using the library {path}. Close it, then try again."),
    ),
    (
        r"the library is locked by another program: .*",
        mark("Another program is using the library. Close it, then try again."),
    ),
    (
        r"the library has schema version .*",
        mark("The library was made by a newer version of MediaSift. Please update MediaSift."),
    ),
    (
        r"the library was written by an older version of MediaSift; .*",
        mark("The library was made by an older version of MediaSift. Scan to upgrade it."),
    ),
    (r"there is no library in (?P<path>.+)", mark("There is no library in {path}.")),
    (
        r"the database in the library folder is not a MediaSift library",
        mark("The database in the library folder is not a MediaSift library."),
    ),
    (
        r"the library folder does not support SQLite's WAL; use a local disk",
        mark("The library cannot be kept in this folder. Use a folder on a disk of this computer."),
    ),
    (
        r"cannot create the library folder (?P<path>.+?): (?P<detail>.+)",
        mark("The library folder {path} cannot be made: {detail}"),
    ),
    (
        r"the library cannot be used: database or disk is full",
        mark("The disk is full. Free some space and try again."),
    ),
    (
        r"the library cannot be used: database disk image is malformed",
        mark("The library's database is damaged."),
    ),
    (
        r"the library cannot be used: (?P<detail>.+)",
        mark("The library cannot be used: {detail}"),
    ),
    (
        r"the library cannot be read: (?P<reason>.+)",
        mark("The library cannot be read: {reason}"),
    ),
    (
        r"cannot back up the library, so it was not upgraded: (?P<detail>.+)",
        mark("The library could not be copied first, so it was not upgraded: {detail}"),
    ),
    # folders added to the library, and folders chosen as a target
    (
        r"(?P<path>.+) overlaps (?P<other>.+), which is already in the library",
        mark("{path} overlaps {other}, which is already in the library."),
    ),
    (r"(?P<path>.+) is already in the library", mark("{path} is already in the library.")),
    (
        r"(?P<path>.+) is not in a folder of the library; add it, or a folder that holds it, "
        r"as a folder first",
        mark("{path} is not in a folder of the library. Add it, or a folder that holds it, first."),
    ),
    (r"(?P<path>.+) is not a folder", mark("{path} is not a folder.")),
    (
        r"(?P<path>.+) is a link(?: that cannot be resolved)?",
        mark("{path} is a link, which MediaSift does not follow."),
    ),
    (
        r"(?P<path>.+) is reached through a link; use its real path",
        mark("{path} is reached through a link. Use its real path."),
    ),
    (r"(?P<path>.+) is in a quarantine folder", mark("{path} is in a quarantine folder.")),
    (r"(?P<path>.+) is read-only", mark("{path} is read-only.")),
    (r"(?P<path>.+) is disabled", mark("The folder {path} is turned off.")),
    (r"(?P<path>.+) does not exist", mark("{path} does not exist.")),
    (r"cannot use (?P<path>.+?): (?P<detail>.+)", mark("{path} cannot be used: {detail}")),
    # files
    (
        r"(?P<path>.+) (?:has changed(?: since it was (?:scanned|planned|removed))?"
        r"|changed while it was being (?:read|copied))",
        mark("{path} has changed. Scan again, then try once more."),
    ),
    (
        r"(?P<path>.+) already exists(?:; MediaSift never overwrites a file, so choose another "
        r"name)?",
        mark("{path} already exists. MediaSift never overwrites a file."),
    ),
    (r"cannot read (?P<path>.+?): (?P<detail>.+)", mark("{path} cannot be read: {detail}")),
    (r"cannot create (?P<path>.+?): (?P<detail>.+)", mark("{path} cannot be made: {detail}")),
    (r"cannot write the report: (?P<detail>.+)", mark("The report cannot be written: {detail}")),
    (
        r"an earlier action was interrupted; .*",
        mark("An earlier action was interrupted. Open the library again to finish it first."),
    ),
    (
        r"group \d+ is not shown now: .+",
        mark(
            "That group is not shown any more, as its files were moved or changed, or are gone. "
            "Nothing was changed."
        ),
    ),
    (r"session \d+ has nothing left to undo", mark("This session has nothing left to undo.")),
    # the phone page
    (
        r"cannot listen on (?P<address>[^:]+(?::[0-9a-f:]+)?): (?P<detail>.+)",
        mark("No connection can be opened on {address}: {detail}"),
    ),
    (
        r"(?P<address>.+) is not an address of a private network",
        mark("{address} is not an address of a private network."),
    ),
    # ffmpeg
    (
        r"(?P<first>(?:ffmpeg|ffprobe) was not found[^;]*); (?P<second>ffprobe was not found.*)",
        "",  # two messages of one kind: each is translated
    ),
    (
        r"(?P<name>ffmpeg|ffprobe) was not found at (?P<path>.+) \(the \[tools\] \w+ setting\)",
        mark("{name} was not found at {path} (the {setting} setting)"),
    ),
    (
        r"(?P<name>ffmpeg|ffprobe) was not found(?: on PATH: install FFmpeg, or set .*)?",
        mark("{name} was not found"),
    ),
    (r"(?:video|tags) cannot be (?:read|changed): (?P<reason>.+)", "{reason}"),
    # settings
    (r"unknown setting: (?P<key>.+)", mark("unknown setting: {key}")),
    (
        r"(?P<key>[\w.]+): expected the path of a program, .*",
        mark("{key}: the path of a program is needed, or nothing to find it by itself"),
    ),
    (r"(?P<key>[\w.]+): expected a whole number", mark("{key}: a whole number is needed")),
    (r"(?P<key>[\w.]+): expected true or false", mark("{key}: {on} or {off} is needed")),
    (
        r"(?P<key>[\w.]+): expected a list of (?:non-empty )?texts",
        mark("{key}: a list of texts is needed"),
    ),
    (
        r"(?P<key>[\w.]+): must be between (?P<low>-?\d+) and (?P<high>-?\d+), got (?P<value>.+)",
        mark("{key}: must be from {low} to {high}, not {value}"),
    ),
    (r"(?P<key>[\w.]+): must be one of (?P<choices>.+)", mark("{key}: must be one of {choices}")),
    (
        r"cannot read (?P<path>.+config\.toml): (?P<detail>.+)",
        mark("The settings file {path} cannot be read: {detail}"),
    ),
    (
        r"(?P<path>.+config\.toml): (?P<reason>.+)",
        mark("The settings file {path} cannot be used: {reason}"),
    ),
    # name templates
    (r"The name template is empty\.", mark("The name template is empty.")),
    (
        r"'(?P<brace>[{}])' at position (?P<position>\d+) (?:is not closed|has no opening).*",
        mark("The brace {brace} at position {position} has no partner."),
    ),
    (
        r"Unknown field '(?P<field>.+)' at position (?P<position>\d+)\. Fields are: (?P<all>.+)\.",
        mark("Unknown field {field} at position {position}. The fields are: {all}."),
    ),
    (
        r"The file name must end with \{ext\}, so files keep their extension\.",
        mark("The file name must end with {ext}, so that files keep their extension."),
    ),
    (
        r"The template (?:starts|ends) with a separator; .*",
        mark("The template must not start or end with a slash."),
    ),
    (r"The template has an empty folder name \('//'\)\.", mark("A folder name is empty (//).")),
)
_PATTERNS = tuple((re.compile(pattern, re.DOTALL), template) for pattern, template in _KNOWN)


def _known(message: str) -> str | None:
    """``message`` in the window's language when it is one of the sentences above."""
    for pattern, template in _PATTERNS:
        match = pattern.fullmatch(message)
        if match is None:
            continue
        parts = match.groupdict()
        if not template:
            return "; ".join(library_text(part) for part in parts.values())
        if "reason" in parts:
            parts["reason"] = library_text(parts["reason"])
            if template == "{reason}":
                return parts["reason"]
        if "name" in parts and "path" in parts:
            parts["setting"] = f"[tools] {parts['name']}"
        if "{on}" in template:
            parts.update(on="true", off="false")  # as they are written in the file
        if "{ext}" in template:
            parts["ext"] = "{ext}"
        return tr_marked(template, **parts)
    return None


def library_text(message: str) -> str:
    """A message of the library in the window's language; itself when it is not known."""
    if language() == ENGLISH:
        return message
    return _known(message) or message


def _of_its_kind(error: MediaSiftError) -> str:
    """For a sentence that is not known: what kind of trouble it is, then the library's words."""
    detail = str(error)
    if isinstance(error, ConfigError):
        return tr("The settings cannot be used: {detail}", detail=detail)
    if isinstance(error, LibraryBusy) and not isinstance(error, SchemaTooNew | MigrationError):
        return tr("Another program is using the library: {detail}", detail=detail)
    if isinstance(error, LibraryError):
        return tr("The library cannot be used: {detail}", detail=detail)
    if isinstance(error, SafetyError):
        return tr("Left as it was, to be safe: {detail}", detail=detail)
    if isinstance(error, FileChanged):
        return tr("A file changed while it was being used: {detail}", detail=detail)
    if isinstance(error, ActionError):
        return tr("A file could not be moved or read: {detail}", detail=detail)
    return detail


def error_text(error: MediaSiftError) -> str:
    """An expected error, for people, in the window's language."""
    if language() == ENGLISH:
        return str(error)
    return _known(str(error)) or _of_its_kind(error)


def system_text(error: OSError) -> str | None:
    """What the system refused, for the refusals a person can do something about."""
    path = str(error.filename or "")
    if error.errno in _FULL:
        return tr("The disk is full. Free some space and try again.")
    if isinstance(error, PermissionError):
        return tr("The system refused access: {path}", path=path)
    if isinstance(error, FileNotFoundError):
        return tr("Not found: {path}", path=path)
    if error.errno == errno.EROFS:
        return tr("This disk is read-only: {path}", path=path)
    return None
