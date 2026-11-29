"""Keeper rules for every media type: where a file is, what it is called, how old it is.

Folder patterns (``[keeper] prefer_folders`` / ``avoid_folders``) are matched against the
folders above a file, root included, case-insensitively and after Unicode normalisation:

- a plain name matches one folder exactly: ``Camera``;
- a name with ``*``, ``?`` or ``[`` is a pattern for one folder: ``WhatsApp*``;
- a text with ``/`` is a pattern for the whole folder path: ``*/Pictures/Saved``.

A list in the settings replaces the built-in one. "backup" is on neither list on purpose:
backups are often where the only originals live, so a folder name says too little either way.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import PurePath

from mediasift.core import paths
from mediasift.core.config import KeeperSettings
from mediasift.core.types import RuleScore
from mediasift.keeper.engine import Candidate, Rule

DEFAULT_PREFER = ("DCIM", "Camera", "Pictures", "Photos", "Music")
DEFAULT_AVOID = (
    "WhatsApp*",
    "Telegram*",
    "Download",
    "Downloads",
    "Cache",
    ".cache",
    "Thumbnails",
    ".thumbnails",
)

_GLOB = re.compile(r"[*?\[]")


def _fold(text: str) -> str:
    """Comparable form of a name: case folded and NFC, as names are compared everywhere."""
    return unicodedata.normalize("NFC", text.casefold())


class FolderPatterns:
    """Matches the folders above a file against a list of names and patterns."""

    def __init__(self, patterns: Sequence[str]) -> None:
        cleaned = [_fold(p.strip().replace("\\", "/").strip("/")) for p in patterns if p.strip()]
        self.patterns = tuple(cleaned)
        self._names = frozenset(p for p in cleaned if "/" not in p and not _GLOB.search(p))
        self._one = tuple(p for p in cleaned if "/" not in p and _GLOB.search(p))
        self._whole = tuple(p for p in cleaned if "/" in p)

    def match(self, folder: PurePath) -> str | None:
        """The first folder name (as written) that matches, or None."""
        parts = [clean for part in folder.parts if (clean := part.strip("/\\"))]
        whole = "/".join(_fold(part) for part in parts)
        for part in parts:
            name = _fold(part)
            if name in self._names or any(fnmatchcase(name, p) for p in self._one):
                return part
        if any(fnmatchcase(whole, p) or fnmatchcase(whole, f"*/{p}") for p in self._whole):
            return parts[-1] if parts else ""
        return None


def _folder(candidate: Candidate) -> PurePath:
    return candidate.record.path.parent


def _shown(text: str) -> str:
    return paths.display_path(text)


class ReadOnlyRule(Rule):
    """Files in a read-only folder cannot be removed, so they are kept first (a hard rule)."""

    name = "read_only"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        if candidate.root.read_only:
            return RuleScore(1.0, "in a read-only folder")
        return RuleScore(0.0)


class AvoidFolderRule(Rule):
    """Files in folders of copies (chat apps, downloads, caches) are given up first."""

    name = "avoid_folder"

    def __init__(self, patterns: Sequence[str] = DEFAULT_AVOID) -> None:
        self.patterns = FolderPatterns(patterns)

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        found = self.patterns.match(_folder(candidate))
        if found is None:
            return RuleScore(1.0, "not in a folder of copies")
        return RuleScore(0.0, f"in {_shown(found)}, a folder of copies")


class PreferFolderRule(Rule):
    """Files in folders where originals live (camera, pictures, music) are kept first."""

    name = "prefer_folder"

    def __init__(self, patterns: Sequence[str] = DEFAULT_PREFER) -> None:
        self.patterns = FolderPatterns(patterns)

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        found = self.patterns.match(_folder(candidate))
        if found is None:
            return RuleScore(0.0)
        return RuleScore(1.0, f"in {_shown(found)}")


class RootRankRule(Rule):
    """The user ranks library folders; a higher rank is kept first."""

    name = "root_rank"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        root = candidate.root
        return RuleScore(
            float(root.prefer_rank), f"in preferred folder {root.path.name or root.path}"
        )


# Names cameras and phones give: IMG_1234, DSC01234, PXL_20230101_..., 20230101_123456.
_ORIGINAL = re.compile(
    r"^(?:img|vid|dsc[nf]?|_dsc|pxl|mvimg|pano|gopr|gh\d\d|dji|p\d{3})[_-]?\d"
    r"|^(?:img|vid|pxl)?[_-]?\d{8}[_-]\d{6}",
)
# Marks of a copy: "copy", "(1)", "- Copy", "_edited", and the same in a few languages.
# Only one or two digits in brackets: "(2019)" in a name is a year, not a copy number.
_COPY = re.compile(
    r"\bcopy\b|\bcopie\b|\bkopie\b|\(\d{1,2}\)|[_\-\s]edited\b|\bedited\b|نسخة|副本",
)


class NameRule(Rule):
    """Names a camera gives beat names that mark a copy; anything else is neutral."""

    name = "name"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        stem = _fold(candidate.record.path.stem)
        if _COPY.search(stem):
            return RuleScore(-1.0, "name of a copy")
        if _ORIGINAL.search(stem):
            return RuleScore(1.0, "original camera name")
        return RuleScore(0.0, "name not marked as a copy")


def _date_text(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M")


class OldestRule(Rule):
    """The first version of a file is the likeliest original: earliest taken, else modified.

    The time taken comes from the file's metadata and survives copying; the modified time
    is the fallback for files without one.
    """

    name = "oldest"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        meta = candidate.metadata
        if meta is not None and meta.taken_at is not None:
            taken = meta.taken_at.replace(tzinfo=None)
            seconds = (taken - datetime(1970, 1, 1)).total_seconds()
            return RuleScore(-seconds, f"taken earlier ({_date_text(taken)})")
        seconds = candidate.record.signature.mtime_ns / 1e9
        try:
            shown = f"older file ({_date_text(datetime.fromtimestamp(seconds))})"
        except (OverflowError, OSError, ValueError):
            shown = "older file"
        return RuleScore(-seconds, shown)


class ShallowPathRule(Rule):
    """A file near the top of its folder is likelier the filed original than a buried copy."""

    name = "shallow_path"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        return RuleScore(-float(len(candidate.record.rel_path.parts)), "shorter path")


class HardLinkRule(Rule):
    """A file with other hard-linked names frees no space when one name goes: keep it."""

    name = "hard_link"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        if candidate.record.signature.nlink > 1:
            return RuleScore(1.0, "has other names (hard links): removing it would free nothing")
        return RuleScore(0.0)


def folder_rules(
    settings: KeeperSettings | None = None,
) -> tuple[AvoidFolderRule, PreferFolderRule]:
    """The folder rules with the user's lists, or the built-in ones where a list is empty."""
    settings = settings or KeeperSettings()
    return (
        AvoidFolderRule(settings.avoid_folders or DEFAULT_AVOID),
        PreferFolderRule(settings.prefer_folders or DEFAULT_PREFER),
    )
