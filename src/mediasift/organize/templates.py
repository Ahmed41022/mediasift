"""Name templates: from a file's facts to a safe, unique path below a target folder.

Organizing moves a file to ``<target root>/<path made from a template>``. That path has to
be valid on Windows and on Linux for any input: Arabic names, emoji, control characters,
reserved device names, very long names, files without a date. So every value is cleaned,
then every path component, and a ``NamePlanner`` hands out names that differ even where the
file system ignores case.

Templates are parsed here by hand rather than with ``str.format``, which would allow
attribute and index access on user input, and they are checked completely when parsed: a bad
template fails before the first file, never in the middle of a run.

Music tags are often missing, and a name made from nothing (``00 Unknown.mp3``) helps nobody.
So a template that uses them follows one rule for each kind of field when the tag is missing:

* text gives a word that says what is missing (``Unknown artist``);
* a number leaves the name together with the text that belongs to it: its brackets and what
  is in them when it stands in brackets, otherwise the text up to the next field, or, when no
  field follows, the text on both sides (``{track:02} {title}`` gives ``Song``,
  ``{album} ({release_year})`` gives ``Album``). A folder of which nothing is left is left out;
* ``{title}`` in the file name, or a file name with no field left, keeps the file's own name.

Everything here is pure. Nothing reads the database or touches a file; what is already on
disk reaches the planner through a function the caller gives it.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath
from typing import NamedTuple

from mediasift.core.errors import ConfigError
from mediasift.core.types import MediaMetadata, MediaType

DEFAULT_TEMPLATE = (
    "{year}/{month:02}/{year}-{month:02}-{day:02} {hour:02}.{minute:02}.{second:02}{ext}"
)
MUSIC_TEMPLATE = "{albumartist}/{album}/{track:02} {title}{ext}"
UNKNOWN_DATE = "Unknown date"
UNKNOWN = "Unknown"
UNKNOWN_ARTIST = "Unknown artist"
UNKNOWN_ALBUM = "Unknown album"
VARIOUS_ARTISTS = "Various Artists"

# Longest component: 255 bytes of UTF-8 on Linux, 255 UTF-16 code units on Windows.
NAME_LIMIT = 255

DATE_FIELDS = ("year", "month", "day", "hour", "minute", "second")
TEXT_FIELDS = ("name", "ext", "type", "make", "model", "camera", "root")
TAG_FIELDS = ("artist", "album", "title", "albumartist", "genre")
TAG_NUMBER_FIELDS = ("track", "disc", "release_year")
COUNTER = "counter"
FIELDS = (*DATE_FIELDS, *TEXT_FIELDS, *TAG_FIELDS, *TAG_NUMBER_FIELDS, COUNTER)

_NUMBER_FIELDS = frozenset((*DATE_FIELDS, *TAG_NUMBER_FIELDS, COUNTER))
# What a missing text tag is called where it is used.
_MISSING_TAGS = {
    "artist": UNKNOWN_ARTIST,
    "album": UNKNOWN_ALBUM,
    "title": "Unknown title",
    "albumartist": UNKNOWN_ARTIST,
    "genre": "Unknown genre",
}
_TEXT_SPECS: dict[str, Callable[[str], str]] = {"lower": str.lower, "upper": str.upper}
_PADDING = re.compile(r"0[1-9]")
# Escaped braces, a field, a separator, a run of plain text, or a brace on its own.
_TOKENS = re.compile(r"\{\{|\}\}|\{[^{}]*\}|[/\\]|[^{}/\\]+|[{}]")

# Characters Windows refuses in a name; control characters and lone surrogates are
# refused as well. Linux only refuses "/" and NUL, which are covered.
_WINDOWS_INVALID = frozenset('<>:"/\\|?*')
_SEPARATORS = "/\\"
_REPLACEMENT = "_"
_TRAILING = " ."

# Device names Windows reserves in every folder, also with an extension and in any case.
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{port}{digit}" for port in ("COM", "LPT") for digit in "0123456789¹²³"}
)

# The end of a file name that shortening keeps (text after the counter and the extension)
# is at most this long, so a shortened name always has room for its stem and its number.
_KEEP_LIMIT = 100

_ZWJ = "‍"

# "3", "03", "3/12", "3 of 12". More digits than this are no track, disc or year.
_LEADING_NUMBER = re.compile(r"\s*(\d{1,4})(?!\d)")
_TOTAL = re.compile(r"\s*\d{1,4}\s*/\s*(\d{1,4})(?!\d)")
# "2004", "2004-05-01", "20040501", "01/05/2004".
_YEAR = re.compile(r"\s*(\d{4})(?:\d{4})?(?!\d)|.*?(?<!\d)(\d{4})(?!\d)", re.DOTALL)
_YEARS = range(1000, 3000)

_OPENING, _CLOSING = "([", ")]"


class TemplateError(ConfigError):
    """A name template cannot be used. Raised when it is parsed, never for one file."""


class ChangeKind(StrEnum):
    """Why a name differs from what the template and the values alone would give."""

    NORMALIZED = "normalized"
    REPLACED = "replaced"
    TRIMMED = "trimmed"
    RESERVED = "reserved"
    EMPTY = "empty"
    SHORTENED = "shortened"
    NO_DATE = "no_date"
    NO_TAG = "no_tag"
    HIDDEN = "hidden"
    EXISTING = "existing"
    NUMBERED = "numbered"


_REASONS = {
    ChangeKind.NORMALIZED: "Unicode composed (NFC)",
    ChangeKind.REPLACED: "characters not allowed in names replaced",
    ChangeKind.TRIMMED: "trailing dots or spaces removed",
    ChangeKind.RESERVED: "reserved Windows name made safe",
    ChangeKind.EMPTY: "empty name replaced",
    ChangeKind.SHORTENED: f"shortened to {NAME_LIMIT} bytes and UTF-16 units",
    ChangeKind.NO_DATE: "no date, so placed in the unknown-date folder",
    ChangeKind.NO_TAG: "the file has no such tag",
    ChangeKind.HIDDEN: "leading dots removed, because such names are hidden",
    ChangeKind.EXISTING: "spelled like the folder already there or already planned",
    ChangeKind.NUMBERED: "name already taken, so numbered",
}


@dataclass(frozen=True, slots=True)
class Change:
    """One change made to a value or a name, so that a preview can say why it differs.

    ``where`` is a field (``"model"``) for changes to a value, and a part of the path
    (``"folder 2"``, ``"file name"``) for changes to a whole component.
    """

    kind: ChangeKind
    where: str
    before: str
    after: str

    def describe(self) -> str:
        """One line for people."""
        return f"{self.where}: {_REASONS[self.kind]} ({self.before!r} -> {self.after!r})"


@dataclass(frozen=True, slots=True)
class MusicTags:
    """The tags of a sound file as templates use them. Text is as the file has it."""

    artist: str | None = None
    album: str | None = None
    title: str | None = None
    album_artist: str | None = None
    genre: str | None = None
    track: int | None = None
    disc: int | None = None
    release_year: int | None = None
    compilation: bool = False

    @classmethod
    def of(cls, metadata: MediaMetadata | None) -> MusicTags:
        """The tags in a file's stored metadata; none when it was not read."""
        if metadata is None:
            return _NO_TAGS
        extra = metadata.extra
        return cls(
            artist=metadata.artist,
            album=metadata.album,
            title=metadata.title,
            album_artist=_optional_text(extra.get("album_artist")),
            genre=_optional_text(extra.get("genre")),
            track=tag_number(metadata.track),
            disc=tag_number(_optional_text(extra.get("disc"))),
            release_year=tag_year(_optional_text(extra.get("date"))),
            compilation=extra.get("compilation") is True,
        )

    def value(self, field_name: str) -> str | int | None:
        """The value of a music field of a template, or None when the file has none.

        The album artist falls back to "Various Artists" for a compilation, then to the
        artist.
        """
        match field_name:
            case "track":
                return self.track
            case "disc":
                return self.disc
            case "release_year":
                return self.release_year
            case "artist":
                return tag_text(self.artist)
            case "album":
                return tag_text(self.album)
            case "title":
                return tag_text(self.title)
            case "genre":
                return tag_text(self.genre)
            case "albumartist":
                various = VARIOUS_ARTISTS if self.compilation else None
                return tag_text(self.album_artist) or various or tag_text(self.artist)
        raise AssertionError(f"{field_name} is not a music field")


_NO_TAGS = MusicTags()


def _optional_text(value: object) -> str | None:
    return None if value is None else str(value)


def tag_text(value: str | None) -> str | None:
    """A tag without the spaces around it, or None when there is nothing in it to see.

    Dots, spaces, control and invisible characters alone make no name, so a tag of only
    those counts as missing.
    """
    text = (value or "").strip().strip("\x00").strip()
    for char in text:
        if char != "." and unicodedata.category(char) not in _UNSEEN:
            return text
    return None


_UNSEEN = frozenset({"Cc", "Cf", "Cs", "Zs", "Zl", "Zp"})


def tag_number(value: str | None) -> int | None:
    """The track or disc number: 3 for "3", "03" and "3/12". Zero means not set."""
    found = _LEADING_NUMBER.match(value or "")
    return (int(found[1]) or None) if found else None


def tag_total(value: str | None) -> int | None:
    """How many tracks there are in all: 12 for "3/12"."""
    found = _TOTAL.match(value or "")
    return (int(found[1]) or None) if found else None


def tag_year(value: str | None) -> int | None:
    """The year of a ``date`` tag, however the rest of it is written."""
    found = _YEAR.match(value or "")
    year = int(found[1] or found[2]) if found else 0
    return year if year in _YEARS else None


@dataclass(frozen=True, slots=True)
class FileFacts:
    """What a template may use about one file. The caller decides the date (see ``dates``)."""

    name: str
    taken_at: datetime | None = None
    media_type: MediaType | None = None
    make: str | None = None
    model: str | None = None
    root: str = ""
    tags: MusicTags = _NO_TAGS


@dataclass(frozen=True, slots=True)
class _Field:
    name: str
    spec: str = ""


_Piece = str | _Field
_Part = tuple[_Piece, ...]


# --- names --------------------------------------------------------------------------


def split_name(name: str) -> tuple[str, str]:
    """Stem and extension, the extension with its dot. A leading dot is part of the stem."""
    dot = name.rfind(".")
    if dot <= 0:
        return name, ""
    return name[:dot], name[dot:]


def name_key(name: str) -> str:
    """Comparison key of a name: NFC and casefolded.

    Casefolding is broader than Windows' own comparison (``ß`` matches ``ss``), so two
    names with the same key may both fit on Windows; two names with different keys never
    clash on either system.
    """
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def safe_name(name: str, *, unknown: str = UNKNOWN) -> tuple[str, tuple[Change, ...]]:
    """A file name made valid on both systems, keeping its extension when shortened."""
    stem, ext = split_name(name)
    stem, changes = _clean_value(stem, "name")
    ext, ext_changes = _clean_extension(ext)
    composed, name_changes = _compose(stem, "", "", ext, where="file name", unknown=unknown)
    return composed, (*changes, *ext_changes, *name_changes)


def _is_invalid(char: str) -> bool:
    return char in _WINDOWS_INVALID or unicodedata.category(char) in ("Cc", "Cs")


def _is_reserved(name: str) -> bool:
    """Windows reserves the base before the first dot, trailing spaces ignored."""
    return name.split(".", 1)[0].rstrip(" ").upper() in _RESERVED


def _char_size(char: str) -> tuple[int, int]:
    return len(char.encode("utf-8", "surrogatepass")), 2 if ord(char) > 0xFFFF else 1


def _size(text: str) -> tuple[int, int]:
    """Encoded length: UTF-8 bytes (Linux) and UTF-16 code units (Windows)."""
    if text.isascii():  # most names, and this is asked several times for each
        return len(text), len(text)
    return len(text.encode("utf-8", "surrogatepass")), len(text) + sum(
        1 for char in text if ord(char) > 0xFFFF
    )


def _fits(text: str, limit: int = NAME_LIMIT) -> bool:
    size_bytes, size_units = _size(text)
    return size_bytes <= limit and size_units <= limit


def _joins_previous(char: str) -> bool:
    """True for code points that belong to the character before them.

    Combining marks, variation selectors, emoji skin tones and tag characters: cutting
    just before one would split what people see as one character.
    """
    code = ord(char)
    return (
        unicodedata.category(char) in ("Mn", "Mc", "Me")
        or char == _ZWJ
        or 0x1F3FB <= code <= 0x1F3FF
        or 0xE0020 <= code <= 0xE007F
    )


def _cut(text: str, max_bytes: int, max_units: int) -> str:
    """Longest start of ``text`` within both limits, never ending inside a character."""
    if max_bytes <= 0 or max_units <= 0:
        return ""
    size_bytes, size_units = _size(text)
    if size_bytes <= max_bytes and size_units <= max_units:
        return text
    used_bytes = used_units = 0
    end = 0
    for index, char in enumerate(text):
        char_bytes, char_units = _char_size(char)
        if used_bytes + char_bytes > max_bytes or used_units + char_units > max_units:
            break
        used_bytes += char_bytes
        used_units += char_units
        end = index + 1
    whole = end
    while whole > 0 and (_joins_previous(text[whole]) or text[whole - 1] == _ZWJ):
        whole -= 1
    # A run of marks with no base at all is cut where it must be, rather than to nothing.
    return unicodedata.normalize("NFC", text[: whole or end])


# --- cleaning -----------------------------------------------------------------------


def _clean_value(value: str, where: str) -> tuple[str, list[Change]]:
    """NFC, and characters no name may hold replaced: a value never adds a folder."""
    changes: list[Change] = []
    text = unicodedata.normalize("NFC", value)
    if text != value:
        changes.append(Change(ChangeKind.NORMALIZED, where, value, text))
    replaced = "".join(_REPLACEMENT if _is_invalid(char) else char for char in text)
    if replaced != text:
        changes.append(Change(ChangeKind.REPLACED, where, text, replaced))
    return replaced, changes


def _clean_extension(ext: str) -> tuple[str, list[Change]]:
    """Clean, and no trailing dots or spaces (``"a."`` has no extension)."""
    text, changes = _clean_value(ext, "ext")
    trimmed = text.rstrip(_TRAILING)
    if trimmed != text:
        changes.append(Change(ChangeKind.TRIMMED, "ext", text, trimmed))
    return trimmed, changes


def _compose(
    head: str, slot: str, tail: str, ext: str, *, where: str, unknown: str
) -> tuple[str, tuple[Change, ...]]:
    """Join one path component and make it valid on both systems.

    ``head`` is what shortening cuts; ``slot`` (the collision number), ``tail`` and
    ``ext`` are kept, so a shortened name keeps its number and its extension. The pieces
    are already clean values; what is checked here is the whole: no trailing dots or
    spaces, not empty, not a reserved device name, NFC across the joins, and within the
    length limits of both systems.
    """
    original = head + slot + tail + ext
    kinds: set[ChangeKind] = set()
    keep = tail + ext
    if not _fits(original) and not _fits(keep, _KEEP_LIMIT):
        ext = _cut(ext, _KEEP_LIMIT, _KEEP_LIMIT)
        ext_bytes, ext_units = _size(ext)
        keep = _cut(tail, _KEEP_LIMIT - ext_bytes, _KEEP_LIMIT - ext_units) + ext
        kinds.add(ChangeKind.SHORTENED)
    # Trimmed before the number goes in, so that "a." and "a. (2)" become "a" and "a (2)".
    kept = keep.rstrip(_TRAILING)
    stem = head if kept else head.rstrip(_TRAILING)
    if (kept, stem) != (keep, head):
        kinds.add(ChangeKind.TRIMMED)
    keep, head = kept, stem
    if not (head or slot or tail.rstrip(_TRAILING)):
        head = unknown
        kinds.add(ChangeKind.EMPTY)
    name, more = _fit(head, slot + keep)
    kinds |= more
    return name, tuple(Change(kind, where, original, name) for kind in ChangeKind if kind in kinds)


def _fit(head: str, kept: str) -> tuple[str, set[ChangeKind]]:
    """Cut ``head`` until ``head + kept`` is a valid name of both systems."""
    kept_bytes, kept_units = _size(kept)
    extra = 0
    while True:
        kinds: set[ChangeKind] = set()
        cut = _cut(head, NAME_LIMIT - kept_bytes - extra, NAME_LIMIT - kept_units - extra)
        if cut != head:
            kinds.add(ChangeKind.SHORTENED)
        joined = cut + kept
        name = unicodedata.normalize("NFC", joined)
        if name != joined:
            kinds.add(ChangeKind.NORMALIZED)
        if not cut and not _fits(name, NAME_LIMIT - 1):
            # A guard only: the kept end is capped whenever a name is too long, so it fits
            # alone. One unit stays free for the reserved-name prefix.
            name = _cut(name, NAME_LIMIT - 1, NAME_LIMIT - 1)
            kinds.add(ChangeKind.SHORTENED)
        stripped = name.rstrip(_TRAILING)
        if stripped != name:
            kinds.add(ChangeKind.TRIMMED)
        name = stripped or _REPLACEMENT
        if not stripped:
            kinds.add(ChangeKind.EMPTY)
        if _is_reserved(name):
            name = _REPLACEMENT + name
            kinds.add(ChangeKind.RESERVED)
        if _fits(name):
            return name, kinds
        extra += max(1, max(_size(name)) - NAME_LIMIT)


# --- parsing ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Template:
    """A parsed name template. Make one with ``Template.parse``.

    ``{field}`` or ``{field:format}``; ``/`` (or ``\\``) separates folders; ``{{`` and
    ``}}`` are literal braces. Numbers take a zero-padded width (``{month:02}``), text
    takes ``:lower`` or ``:upper``. The file name ends with ``{ext}``, so no file loses its
    extension. Without a date, the components that use a date field are replaced by one
    ``unknown_date`` folder and the file keeps its own name. An empty component becomes
    ``unknown``. Missing music tags follow the rule in the module docstring.
    ``{counter}`` numbers files whose names would otherwise be equal, from 1;
    without it the second file gets `` (2)`` before the extension.
    """

    text: str
    folders: tuple[_Part, ...]
    file_name: _Part
    unknown_date: str = UNKNOWN_DATE
    unknown: str = UNKNOWN

    @classmethod
    def parse(
        cls, text: str, *, unknown_date: str = UNKNOWN_DATE, unknown: str = UNKNOWN
    ) -> Template:
        """Parse and check ``text``; ``TemplateError`` says what is wrong and where."""
        parts = _parse_parts(text)
        _check_parts(parts)
        return cls(
            text,
            tuple(parts[:-1]),
            parts[-1],
            _check_word(unknown_date, "The unknown-date folder"),
            _check_word(unknown, "The name for empty values"),
        )

    @property
    def fields(self) -> frozenset[str]:
        """Names of the fields the template uses."""
        return frozenset(
            piece.name
            for part in (*self.folders, self.file_name)
            for piece in part
            if isinstance(piece, _Field)
        )

    @property
    def uses_date(self) -> bool:
        """True when some component needs the file's date."""
        return not self.fields.isdisjoint(DATE_FIELDS)

    @property
    def counter(self) -> _Field | None:
        """The ``{counter}`` field, when the template numbers collisions itself."""
        return next(
            (p for p in self.file_name if isinstance(p, _Field) and p.name == COUNTER), None
        )

    def render(self, facts: FileFacts) -> RenderedPath:
        """Fill in one file's values. Never fails: odd values are made safe and reported."""
        values = _Values(facts)
        folders, file_part, changes = self._shape(facts)
        names: list[str] = []
        for index, part in enumerate(folders, 1):
            text = _visible(part, values, f"folder {index}", changes)
            name, name_changes = _compose(
                text, "", "", "", where=f"folder {index}", unknown=self.unknown
            )
            names.append(name)
            changes.extend(name_changes)
        counter = self.counter
        body = file_part[:-1]
        cut = body.index(counter) if counter in body else len(body)
        return RenderedPath(
            folders=tuple(names),
            head=_visible(body[:cut], values, "file name", changes),
            tail="".join(values.text(piece) for piece in body[cut + 1 :]),
            ext=values.text(file_part[-1]),
            counter=counter,
            unknown=self.unknown,
            changes=(*values.changes, *changes),
        )

    def _shape(self, facts: FileFacts) -> tuple[list[_Part], _Part, list[Change]]:
        """Components to fill in: what needs a date or a tag the file lacks is replaced."""
        folders, file_part, changes = self._without_date(facts)
        tags = facts.tags
        used = self.fields
        missing = [f for f in (*TAG_FIELDS, *TAG_NUMBER_FIELDS) if f in used and not tags.value(f)]
        if not missing:
            return folders, file_part, changes
        gone = frozenset(missing).intersection(TAG_NUMBER_FIELDS)
        folders = [kept for part in folders if (kept := _without_numbers(part, gone))]
        body = _without_numbers(file_part[:-1], gone)
        names = {piece.name for piece in body if isinstance(piece, _Field)}
        if ("title" in missing and "title" in names) or not names - {COUNTER}:
            body = _own_name(self.counter)
        changes.extend(Change(ChangeKind.NO_TAG, f, "", _MISSING_TAGS.get(f, "")) for f in missing)
        return folders, (*body, file_part[-1]), changes

    def _without_date(self, facts: FileFacts) -> tuple[list[_Part], _Part, list[Change]]:
        """Components to fill in: without a date, the unknown-date folder replaces dates."""
        if facts.taken_at is not None or not self.uses_date:
            return list(self.folders), self.file_name, []
        folders: list[_Part] = []
        placed = False
        for part in self.folders:
            if not _uses_date(part):
                folders.append(part)
            elif not placed:
                folders.append((self.unknown_date,))
                placed = True
        file_part = self.file_name
        if _uses_date(file_part):
            file_part = (*_own_name(self.counter), file_part[-1])
            if not placed:
                folders.append((self.unknown_date,))
        change = Change(ChangeKind.NO_DATE, "date", "", self.unknown_date)
        return folders, file_part, [change]


def _uses_date(part: _Part) -> bool:
    return any(isinstance(piece, _Field) and piece.name in DATE_FIELDS for piece in part)


def _own_name(counter: _Field | None) -> _Part:
    """The file name that keeps the file's own name."""
    return (_Field("name"), *([counter] if counter else []))


def _without_numbers(part: _Part, gone: Collection[str]) -> _Part:
    """``part`` without the fields in ``gone`` and the text that belongs to each.

    See the module docstring for the rule. Empty when nothing is left.
    """
    kept: list[_Piece] = []
    rest = list(part)
    while rest:
        piece = rest.pop(0)
        if isinstance(piece, str) or piece.name not in gone:
            kept.append(piece)
            continue
        before = kept.pop() if kept and isinstance(kept[-1], str) else ""
        after = rest.pop(0) if rest and isinstance(rest[0], str) else ""
        assert isinstance(before, str) and isinstance(after, str)
        more = any(isinstance(later, _Field) for later in rest)
        text = _text_left(before, after, starts=not kept, more=more)
        if text:
            kept.append(text)
    return tuple(kept)


def _text_left(before: str, after: str, *, starts: bool, more: bool) -> str:
    """What stays of the text on both sides of a number that is left out.

    ``starts``: nothing comes before it; ``more``: another field comes after it.
    """
    opened = _open_bracket(before)
    closed = _close_bracket(after)
    if opened is not None and closed is not None:
        before, after = before[:opened].rstrip(" "), after[closed + 1 :]
        if starts and not before:
            return ""
        return before + after if more or after else before.rstrip(" -_,.")
    if closed is not None:  # the last thing inside brackets that hold something else too
        return after[closed:]
    return before if more else ""


def _open_bracket(text: str) -> int | None:
    """Where the last bracket opens that ``text`` does not close."""
    depth = 0
    for index in range(len(text) - 1, -1, -1):
        if text[index] in _CLOSING:
            depth += 1
        elif text[index] in _OPENING:
            if depth == 0:
                return index
            depth -= 1
    return None


def _close_bracket(text: str) -> int | None:
    """Where the first bracket closes that ``text`` did not open."""
    depth = 0
    for index, char in enumerate(text):
        if char in _OPENING:
            depth += 1
        elif char in _CLOSING:
            if depth == 0:
                return index
            depth -= 1
    return None


def _parse_parts(text: str) -> list[_Part]:
    """Split the template into components of literal text and fields."""
    if not text:
        raise TemplateError("The name template is empty.")
    parts: list[list[_Piece]] = [[]]
    for match in _TOKENS.finditer(text):
        token, position = match.group(), match.start() + 1
        if token in _SEPARATORS:
            parts.append([])
        elif token == "{":
            raise TemplateError(
                f"'{{' at position {position} is not closed by '}}'; write '{{{{' for a brace."
            )
        elif token == "}":
            raise TemplateError(
                f"'}}' at position {position} has no opening '{{'; write '}}}}' for a brace."
            )
        elif token.startswith("{") and token != "{{":
            parts[-1].append(_parse_field(token[1:-1], position))
        elif parts[-1] and isinstance(parts[-1][-1], str):
            parts[-1][-1] += token[0] if token in ("{{", "}}") else token
        else:
            parts[-1].append(token[0] if token in ("{{", "}}") else token)
    return [
        tuple(unicodedata.normalize("NFC", p) if isinstance(p, str) else p for p in part)
        for part in parts
    ]


def _parse_field(inner: str, position: int) -> _Field:
    name, colon, spec = inner.partition(":")
    if not name:
        raise TemplateError(f"Empty field '{{{inner}}}' at position {position}.")
    if name not in FIELDS:
        raise TemplateError(
            f"Unknown field '{{{name}}}' at position {position}. Fields are: {', '.join(FIELDS)}."
        )
    if colon and name in _NUMBER_FIELDS and not _PADDING.fullmatch(spec):
        raise TemplateError(
            f"'{{{inner}}}' at position {position}: a number takes a zero-padded width "
            "such as ':02', or no format."
        )
    if colon and name not in _NUMBER_FIELDS and spec not in _TEXT_SPECS:
        raise TemplateError(
            f"'{{{inner}}}' at position {position}: text takes ':lower' or ':upper', or no format."
        )
    return _Field(name, spec)


def _check_parts(parts: list[_Part]) -> None:
    """Refuse templates that could leave the target folder or lose the extension."""
    last = len(parts) - 1
    for index, part in enumerate(parts):
        if not part:
            if index == 0:
                raise TemplateError(
                    "The template starts with a separator; it must be relative to the "
                    "target folder."
                )
            if index == last:
                raise TemplateError(
                    "The template ends with a separator; its last part is the file name."
                )
            raise TemplateError("The template has an empty folder name ('//').")
        _check_literals(part)
        if index < last:
            _check_folder(part)
    file_part = parts[last]
    end = file_part[-1]
    if not (isinstance(end, _Field) and end.name == "ext"):
        raise TemplateError("The file name must end with {ext}, so files keep their extension.")
    counters = [p for part in parts for p in part if isinstance(p, _Field) and p.name == COUNTER]
    if len(counters) > 1:
        raise TemplateError("{counter} can be used only once.")
    if counters and counters[0] not in file_part:
        raise TemplateError("{counter} belongs in the file name, not in a folder.")


def _check_literals(part: _Part) -> None:
    for piece in part:
        if not isinstance(piece, str):
            continue
        bad = sorted({char for char in piece if _is_invalid(char)})
        if bad:
            shown = " ".join(repr(char) for char in bad)
            raise TemplateError(
                f"The template text {piece!r} contains {shown}, which names cannot hold on Windows."
            )


def _check_folder(part: _Part) -> None:
    if all(isinstance(piece, str) for piece in part):
        _check_word("".join(map(str, part)), "The folder name")
        return
    end = part[-1]
    if isinstance(end, str) and end.endswith(tuple(_TRAILING)):
        raise TemplateError(
            f"A folder ending in {end!r} would end with a dot or a space, which Windows removes."
        )


def _check_word(text: str, what: str) -> str:
    """A fixed name must be usable as it is: it is never silently altered."""
    text = unicodedata.normalize("NFC", text)
    if any(char in _SEPARATORS for char in text):
        raise TemplateError(f"{what} {text!r} must be one name, without '/' or '\\'.")
    if text in (".", ".."):
        raise TemplateError(f"{what} cannot be {text!r}.")
    _check_literals((text,))
    if not text:
        raise TemplateError(f"{what} cannot be empty.")
    name, changes = _compose(text, "", "", "", where="name", unknown=_REPLACEMENT)
    if changes:
        reasons = "; ".join(_REFUSALS.get(change.kind, "it is not valid") for change in changes)
        raise TemplateError(f"{what} {text!r} cannot be used: {reasons}.")
    return name


_REFUSALS = {
    ChangeKind.TRIMMED: "it ends with a dot or a space, which Windows removes",
    ChangeKind.RESERVED: "it is a device name reserved by Windows",
    ChangeKind.SHORTENED: f"it is longer than {NAME_LIMIT} bytes",
}


# --- filling in ---------------------------------------------------------------------


class _Values:
    """The cleaned value of each field for one file, each change reported once."""

    def __init__(self, facts: FileFacts) -> None:
        self._facts = facts
        self._cache: dict[_Field, str] = {}
        self.changes: list[Change] = []

    def text(self, piece: _Piece) -> str:
        if isinstance(piece, str):
            return piece
        if piece not in self._cache:
            self._cache[piece] = self._compute(piece)
        return self._cache[piece]

    def _compute(self, piece: _Field) -> str:
        raw = _raw_value(piece.name, self._facts)
        if isinstance(raw, int):
            return str(raw).zfill(int(piece.spec[1:]) if piece.spec else 0)
        if piece.spec:
            raw = _TEXT_SPECS[piece.spec](raw)
        if piece.name == "ext":
            text, changes = _clean_extension(raw)
        else:
            text, changes = _clean_value(raw, piece.name)
        self.changes.extend(change for change in changes if change not in self.changes)
        return text


def _visible(part: _Part, values: _Values, where: str, changes: list[Change]) -> str:
    """The text of a component, which a music tag at its start must not make hidden.

    "...And Justice for All" as a folder is hidden on Linux, and a scan skips hidden names on
    both systems: the songs would be gone from the library after organizing.
    """
    text = "".join(values.text(piece) for piece in part)
    first = part[0] if part else ""
    if not (text.startswith(".") and isinstance(first, _Field) and first.name in TAG_FIELDS):
        return text
    shown = text.lstrip(_TRAILING)
    changes.append(Change(ChangeKind.HIDDEN, where, text, shown))
    return shown


def _raw_value(name: str, facts: FileFacts) -> str | int:
    if name in _MISSING_TAGS or name in TAG_NUMBER_FIELDS:
        # A missing number never gets here: ``Template`` leaves its field out.
        return facts.tags.value(name) or _MISSING_TAGS[name]
    if name in DATE_FIELDS:
        taken = facts.taken_at
        return 0 if taken is None else int(getattr(taken, name))
    stem, ext = split_name(facts.name)
    match name:
        case "name":
            return stem
        case "ext":
            return ext.lower()
        case "type":
            return facts.media_type.value if facts.media_type else "other"
        case "make":
            return _tag(facts.make)
        case "model":
            return _tag(facts.model)
        case "camera":
            return camera_name(facts.make, facts.model)
        case "root":
            return facts.root
    raise AssertionError(f"field {name} has no value")  # parse() refuses unknown fields


def _tag(value: str | None) -> str:
    """EXIF text is often padded with spaces or NUL bytes."""
    return (value or "").strip(" \t\r\n\x00")


def camera_name(make: str | None, model: str | None) -> str:
    """Make and model, without the make twice (``Canon`` + ``Canon EOS R5``)."""
    make, model = _tag(make), _tag(model)
    if not make or not model:
        return make or model
    if model.casefold().startswith(make.casefold().split()[0]):
        return model
    return f"{make} {model}"


@dataclass(frozen=True, slots=True)
class RenderedPath:
    """A template filled in for one file: safe folders and the parts of the file name.

    The file name is made per number, because a number can make shortening cut more.
    ``changes`` covers the values and the folders; ``file_name`` reports its own.
    """

    folders: tuple[str, ...]
    head: str
    tail: str
    ext: str
    counter: _Field | None
    unknown: str
    changes: tuple[Change, ...]

    def slot(self, number: int) -> str:
        """The collision number as it appears in the name."""
        if self.counter is not None:
            spec = self.counter.spec
            return str(number).zfill(int(spec[1:]) if spec else 0)
        return "" if number <= 1 else f" ({number})"

    def file_name(self, number: int = 1) -> tuple[str, tuple[Change, ...]]:
        """The safe file name with collision number ``number`` (1 for the first)."""
        return _compose(
            self.head,
            self.slot(number),
            self.tail,
            self.ext,
            where="file name",
            unknown=self.unknown,
        )

    def path(self, number: int = 1) -> PurePosixPath:
        """Relative path below the target root, before collisions are looked at."""
        return PurePosixPath(*self.folders, self.file_name(number)[0])


# --- collisions ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Listing:
    """What is already inside one folder of the target, as the caller found it."""

    files: Collection[str] = ()
    folders: Collection[str] = ()


ListFolder = Callable[[PurePosixPath], Listing]


@dataclass(frozen=True, slots=True)
class Placement:
    """Where one file goes. ``in_place`` when that is where it already is."""

    path: PurePosixPath
    in_place: bool
    number: int
    changes: tuple[Change, ...]


class _Entry(NamedTuple):
    name: str
    is_folder: bool
    planned: bool


@dataclass(slots=True)
class _Folder:
    path: PurePosixPath
    on_disk: bool
    loaded: bool = False
    entries: dict[str, _Entry] = field(default_factory=dict)
    children: dict[str, _Folder] = field(default_factory=dict)
    # For each file name asked for: the number it got last. All lower ones are taken for good.
    numbers: dict[tuple[str, str, str, _Field | None, str], int] = field(default_factory=dict)


class NamePlanner:
    """Hands out unique paths below one target root, in a stable order.

    Names are compared by ``name_key`` (NFC and case), because names differing only in
    case are the same file on Windows. What is on disk comes from ``listing``, called at
    most once per existing folder; every name there stays taken, even a file the same plan
    moves away, so the order of the moves never matters. The one exception is the file's
    own current name (``current``): a file planned to where it already is is in place, not a
    collision, and may change only the case of its name. A folder is reused when it is
    already there or already planned, in that spelling. The same placements in the same
    order always give the same paths, so a dry run and the real run agree.
    """

    def __init__(self, listing: ListFolder | None = None) -> None:
        self._listing = listing
        self._root = _Folder(PurePosixPath(), on_disk=True)

    def place(self, rendered: RenderedPath, *, current: PurePosixPath | None = None) -> Placement:
        """Reserve a path for one file; ``current`` is where it is now, if below the root."""
        changes = list(rendered.changes)
        folder = self._root
        for index, wanted in enumerate(rendered.folders, 1):
            folder = self._enter(folder, wanted, f"folder {index}", rendered.unknown, changes)
        entries = self._entries(folder)
        asked = (rendered.head, rendered.tail, rendered.ext, rendered.counter, rendered.unknown)
        begin = 1
        if current is None or current.parent != folder.path:
            # Thousands of files can want one name (a date without a time), and each would try
            # all the numbers of those before it. A file that is in this folder already does,
            # as it may have a lower number that is its own.
            begin = folder.numbers.get(asked, 0) + 1
        for number in itertools.count(begin):
            name, name_changes = rendered.file_name(number)
            path = folder.path / name
            key = name_key(name)
            entry = entries.get(key)
            # Free, or taken on disk by this very file: it stays, or changes case only.
            is_self = (
                entry is not None
                and not entry.planned
                and current in (path, folder.path / entry.name)
            )
            if entry is None or is_self:
                entries[key] = _Entry(name, is_folder=False, planned=True)
                if entry is None:
                    folder.numbers[asked] = max(number, folder.numbers.get(asked, 0))
                changes.extend(name_changes)
                if number > 1:
                    first = rendered.file_name(1)[0]
                    changes.append(Change(ChangeKind.NUMBERED, "file name", first, name))
                return Placement(path, path == current, number, tuple(changes))
        raise AssertionError("unreachable")  # pragma: no cover

    def _entries(self, folder: _Folder) -> dict[str, _Entry]:
        """Names in ``folder``, read from disk the first time it is used."""
        if folder.on_disk and not folder.loaded and self._listing is not None:
            listing = self._listing(folder.path)
            for name in sorted(listing.folders):
                folder.entries.setdefault(name_key(name), _Entry(name, True, planned=False))
            for name in sorted(listing.files):
                folder.entries.setdefault(name_key(name), _Entry(name, False, planned=False))
        folder.loaded = True
        return folder.entries

    def _enter(
        self, parent: _Folder, wanted: str, where: str, unknown: str, changes: list[Change]
    ) -> _Folder:
        """The child folder for ``wanted``: an existing one, or a new name not taken by a file."""
        entries = self._entries(parent)
        for number in itertools.count(1):
            name = wanted
            if number > 1:
                name = _compose(wanted, f" ({number})", "", "", where=where, unknown=unknown)[0]
            key = name_key(name)
            entry = entries.get(key)
            if entry is not None and not entry.is_folder:
                continue
            if entry is None:
                entry = _Entry(name, is_folder=True, planned=True)
                entries[key] = entry
            if number > 1:
                changes.append(Change(ChangeKind.NUMBERED, where, wanted, entry.name))
            elif entry.name != wanted:
                changes.append(Change(ChangeKind.EXISTING, where, wanted, entry.name))
            if key not in parent.children:
                on_disk = parent.on_disk and not entry.planned
                parent.children[key] = _Folder(parent.path / entry.name, on_disk)
            return parent.children[key]
        raise AssertionError("unreachable")  # pragma: no cover
