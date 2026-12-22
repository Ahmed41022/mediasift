"""The changes on the Rules page that are not saved yet, and the folder names behind them.

No Qt here. A draft is kept per kind of group, laid over what the library has saved (or over
the built-in rules, after "Back to the built-in rules"). It holds only what differs from that,
so putting a control back where it was leaves nothing to save.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from mediasift.api import FolderInfo, RuleChanges, RuleInfo, RuleSetInfo

PREFER, AVOID, NEUTRAL = "prefer", "avoid", "neutral"
"""The places of a folder, as ``FolderInfo.place`` says them."""
NORMAL, OFF = "normal", "off"
BELOW = "/*"
"""Added to a chosen folder: its second entry, for everything below it."""

_SPECIAL = re.compile(r"([*?\[])")
_ESCAPED = re.compile(r"\[([*?\[])\]")
_DRIVE = re.compile(r"[A-Za-z]:(/|$)")


def folder_key(name: str) -> str:
    """The form in which the library takes two spellings of a folder pattern to be one."""
    cleaned = name.strip().replace("\\", "/").strip("/") if name.strip() else ""
    return unicodedata.normalize("NFC", cleaned.casefold())


def _entries(path: str) -> tuple[str, ...]:
    """A folder path as patterns that hold its files and those of every folder below it."""
    base = path.removesuffix(BELOW)
    return (base, base + BELOW) if folder_key(base) else ()


def chosen_folder(path: str) -> tuple[str, ...]:
    """The patterns for a folder chosen in the system's dialog: it and all below it, with every
    character taken literally (a folder may well be called ``Trip [2020]``)."""
    literal = _SPECIAL.sub(r"[\1]", path.replace("\\", "/")).rstrip("/")
    if literal.startswith("//"):
        # A network share is one part of a path to the library, written with a backslash,
        # which a pattern cannot name: "?" stands for it.
        server, _, rest = literal.lstrip("/").partition("/")
        share, slash, below = rest.partition("/")
        literal = f"{server}?{share}{slash}{below}"
    return _entries(literal)


def typed_folder(text: str) -> tuple[str, ...]:
    """The patterns for a folder typed by name: as in ``config.toml``, but ``[`` is literal, and
    a path (with a slash) takes everything below it, as a chosen folder does."""
    name = text.strip().replace("\\", "/").replace("[", "[[]")
    if not folder_key(name):
        return ()
    if "/" not in name.strip("/"):
        return (name.strip("/"),)
    return _entries(name.rstrip("/"))


def shown_name(name: str) -> str:
    """A pattern as a person reads it: literal characters unescaped, a drive path as typed."""
    text = _ESCAPED.sub(r"\1", name)
    return text.replace("/", os.sep) if _DRIVE.match(text) else text


@dataclass(frozen=True, slots=True)
class FolderRow:
    """One line of a folder list: a name, or a folder with everything below it (two names)."""

    names: tuple[str, ...]
    source: str

    @property
    def name(self) -> str:
        return self.names[0]

    @property
    def below(self) -> bool:
        return len(self.names) > 1


def folder_rows(folders: Iterable[FolderInfo], place: str) -> list[FolderRow]:
    """The folders in ``place``, a folder and its "everything below" shown as one line."""
    found = [folder for folder in folders if folder.place == place]
    by_key = {folder_key(folder.name): folder for folder in found}
    rows: list[FolderRow] = []
    for folder in found:
        key = folder_key(folder.name)
        if key.endswith(BELOW) and key.removesuffix(BELOW) in by_key:
            continue  # shown with the folder itself
        below = by_key.get(key + BELOW)
        names = (folder.name,) if below is None else (folder.name, below.name)
        rows.append(FolderRow(names, folder.source))
    return rows


@dataclass(frozen=True, slots=True)
class Loaded:
    """What the library says about one kind: its rules in force, and the folder lists as they
    are without anything changed by the user (built in, or from ``config.toml``)."""

    info: RuleSetInfo
    built_in_folders: tuple[FolderInfo, ...]


@dataclass(slots=True)
class Draft:
    """What is changed on the page, for one kind, and not saved."""

    levels: dict[str, str] = field(default_factory=dict)
    folders: dict[str, tuple[str, str]] = field(default_factory=dict)  # key: (name, place)
    folders_first: bool | None = None
    from_built_in: bool = False

    def changes(self) -> RuleChanges:
        """The request to hand to the library, with ``from_built_in``."""
        folders = dict(self.folders.values())
        return RuleChanges(dict(self.levels), folders, self.folders_first)

    def is_empty(self, saved: RuleSetInfo) -> bool:
        """True when saving would change nothing."""
        reset = self.from_built_in and saved.changed
        return not (reset or self.levels or self.folders or self.folders_first is not None)

    # --- rules ---

    def _base_level(self, rule: RuleInfo) -> str:
        return rule.built_in_level if self.from_built_in else rule.level

    def level(self, rule: RuleInfo) -> str:
        return self.levels.get(rule.code, self._base_level(rule))

    def set_level(self, rule: RuleInfo, level: str) -> None:
        if level == self._base_level(rule):
            self.levels.pop(rule.code, None)
        else:
            self.levels[rule.code] = level

    def first(self, saved: RuleSetInfo) -> bool:
        """Whether the folders come before quality, with the draft laid over."""
        if self.folders_first is not None:
            return self.folders_first
        return False if self.from_built_in else saved.folders_first

    def set_first(self, saved: RuleSetInfo, value: bool) -> None:
        base = False if self.from_built_in else saved.folders_first
        self.folders_first = None if value == base else value

    # --- folders ---

    def _base_folders(self, loaded: Loaded) -> tuple[FolderInfo, ...]:
        return loaded.built_in_folders if self.from_built_in else loaded.info.folders

    def folders_shown(self, loaded: Loaded) -> tuple[FolderInfo, ...]:
        """Every folder with its place as the draft would have it."""
        rest = dict(self.folders)
        found: list[FolderInfo] = []
        for folder in self._base_folders(loaded):
            changed = rest.pop(folder_key(folder.name), None)
            if changed is None:
                found.append(folder)
            else:
                found.append(FolderInfo(folder.name, changed[1], "rules"))
        found += [FolderInfo(name, place, "rules") for name, place in rest.values()]
        return tuple(dict.fromkeys(found))

    def place_folders(self, loaded: Loaded, names: Iterable[str], place: str) -> None:
        """Put the folders in ``place`` (``neutral``: on neither list)."""
        base = _places(self._base_folders(loaded))
        for name in names:
            key = folder_key(name)
            if base.get(key, {NEUTRAL}) == {place}:
                self.folders.pop(key, None)
            else:
                self.folders[key] = (name, place)


def _places(folders: Iterable[FolderInfo]) -> Mapping[str, set[str]]:
    found: dict[str, set[str]] = {}
    for folder in folders:
        found.setdefault(folder_key(folder.name), set()).add(folder.place)
    return found
