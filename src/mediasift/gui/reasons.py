"""Why a file is kept, removed or left open, in the language of the window.

The library stores a reason as an English sentence (``MemberInfo.reason``), and says what a
keeper rule found in the same words (``RuleEffect.reason``). They are read back here by the
wordings they are made of, in :data:`_SENTENCES` and :data:`_PARTS`, and said in the language in
use; in English a reason is shown as the library wrote it. ``tests/gui/test_reasons.py`` makes
the real rules and decisions say everything they can and fails for what is not known here.

``kept: higher resolution (4000×3000), in Camera`` is a list of parts. The comma between them
also stands inside some parts, and a folder may be called anything, even ``Camera, sharper``. So
the text is cut where the pieces make the most sense together: every way of cutting it at the
commas is weighed (:func:`_cut`), and where the file's ``path`` is given a folder must be one of
those above it. What is not known stays as it is, as one piece that cannot disturb the rest.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePath

from mediasift.api import FileExplanation, MemberInfo
from mediasift.gui.i18n import (
    ENGLISH,
    is_right_to_left,
    isolate,
    isolate_in_rtl,
    language,
    mark,
    tr,
    tr_marked,
)

_KEPT = "kept: "
_COMMA = ", "

_WORDS = frozenset(
    {
        mark("date"),
        mark("camera"),
        mark("location"),
        mark("artist"),
        mark("title"),
        mark("album"),
        mark("track"),
        mark("cover"),
        mark("disabled"),
        mark("missing"),
        mark("error"),
        mark("placeholder"),
    }
)
"""What the library fills in as a word of its own, and not as a name, a size or a number."""
_WORD = "(?:" + "|".join(sorted(_WORDS)) + ")"
_NO_CODEC = mark("unknown codec")
_CLOCK = r"\d+(?::\d\d)+"

_FIELDS: Mapping[str, str] = {
    "name": r".+",
    "folder": r".+",
    "size": r"\d+×\d+",
    "time": r"\d+-\d\d-\d\d \d\d:\d\d",
    "range": f"{_CLOCK}–{_CLOCK}",
    "seconds": r"\d+\.\d",
    "count": r"\d+",
    "quality": r"\d+",
    "format": r"[^\s,]*",
    "codec": r"[^(),]*",
    "detail": r"[\d.]+ (?:[kM]bit/s|kHz)",
    "frequency": r"\d+ kHz",
    "facts": f"{_WORD}(?:, {_WORD})*",
    "why": _WORD,
}
"""What may stand in each place of a wording."""
_OWN_WORDS = frozenset({"facts", "why", "codec"})
"""Places that hold words to translate. Never a name: a folder may be called ``camera``."""
_MOST_COMMAS = 8
"""More than any part has, apart from a folder's name: longer pieces need not be tried."""


@dataclass(frozen=True, slots=True)
class _Wording:
    """A sentence of the library: ``template`` as it is translated, ``pattern`` to know it by."""

    template: str
    pattern: re.Pattern[str]

    @classmethod
    def of(cls, template: str) -> _Wording:
        pattern = "".join(
            re.escape(text) + ("" if name is None else f"(?P<{name}>{_FIELDS[name]})")
            for text, name, _, _ in string.Formatter().parse(template)
        )
        return cls(template, re.compile(pattern, re.DOTALL))

    def read(self, text: str) -> _Known | None:
        found = self.pattern.fullmatch(text)
        return None if found is None else _Known(self.template, found.groupdict())


@dataclass(frozen=True, slots=True)
class _Known:
    """A piece of a reason that is understood: its wording and what it was filled with."""

    template: str
    values: Mapping[str, str]

    def text(self) -> str:
        return tr_marked(self.template, **{n: _value(n, v) for n, v in self.values.items()})


_Piece = _Known | str  # a str is a piece that is not known, as the library wrote it


def _value(name: str, value: str) -> str:
    if name not in _OWN_WORDS:
        return value
    words = value.split(_COMMA)
    return tr(", ").join(tr_marked(w) if w in _WORDS or w == _NO_CODEC else w for w in words)


_SENTENCES = tuple(
    _Wording.of(template)
    for template in (
        # what is decided whatever the rules say (match/decisions.py)
        mark("same sound, different picture: check before removing"),
        mark("the full video: the others are parts of it"),
        mark("kept: has sound the others lack"),
        mark("kept: the recording the others were compared with"),
        mark("kept: nothing sets the files apart, so the first one found"),
        mark("has sound the kept file lacks: check before removing"),
        mark("may have sound the kept file lacks: check before removing"),
        mark("nearly the same sound: listen before deciding"),
        mark("lossless, which the kept file is not: check before removing"),
        mark("longer than the kept file: check before removing"),
        mark("a larger picture without sound: check before removing"),
        mark("same artist and title in the tags, sound not compared: listen before deciding"),
        mark("in a read-only folder: it cannot be removed"),
        mark("another name of {name} (hard link): removing it frees nothing"),
        mark("original of {name}"),
        mark("edited version of {name}"),
        mark("the best developed picture beside {name}"),
        mark("the raw file beside {name}"),
        mark("burst: {name} looks best, the rest is up to you"),
        mark("a part of {name}, {range}"),
        mark("a part of {name}"),
        mark("duplicate of {name}"),
        mark("not available ({why})"),
        # what goes along with a removed file (actions/plan.py)
        mark("motion part of the Live Photo {name}: it goes with the photo"),
    )
)

_FOLDERS = tuple(
    _Wording.of(template)
    for template in (
        mark("in {folder}, a folder of copies"),
        mark("in preferred folder {folder}"),
        mark("in {folder}"),
    )
)
_PARTS = tuple(
    _Wording.of(template)
    for template in (
        # every kind (keeper/rules.py)
        mark("in a read-only folder"),
        mark("not in a folder of copies"),
        mark("original camera name"),
        mark("name of a copy"),
        mark("name not marked as a copy"),
        mark("taken earlier ({time})"),
        mark("older file ({time})"),
        mark("older file"),
        mark("shorter path"),
        mark("has other names (hard links): removing it would free nothing"),
        # pictures
        mark("higher resolution ({size})"),
        mark("more real detail at the same size"),
        mark("less compressed (JPEG quality about {quality})"),
        mark("more detail stored per pixel"),
        mark("sharper"),
        mark("better exposed (less clipped)"),
        mark("more complete metadata ({facts})"),
        mark("has EXIF"),
        mark("{format} is more likely the original format"),
        # videos
        mark("has sound"),
        mark("real detail at {size}: the larger copy shows no more"),
        mark("smoother motion ({count} frames a second)"),
        mark("HDR colour"),
        mark("10-bit colour"),
        mark("better picture quality ({codec}, {detail})"),
        mark("higher bit rate ({detail})"),
        mark("longer ({seconds} s)"),
        # sounds
        mark("lossless ({codec})"),
        mark("lossless ({codec}), though its sound ends at {frequency}"),
        mark("has sound above {frequency} that another file lacks"),
        mark("stereo, unlike another file"),
        mark("better sound quality ({codec}, {detail})"),
        mark("better sound quality on paper ({codec}, {detail})"),
        mark("more detail ({detail})"),
        mark("more complete tags ({facts})"),
        mark("has tags, though their text is damaged"),
        mark("name of a voice note, converted"),
        mark("name or format of a voice recorder"),
        mark("name of a recorder"),
    )
)


def reason_text(text: str, path: PurePath | None = None) -> str:
    """A reason of the library in the language in use; in English, ``text`` unchanged.

    ``path``: the file the reason is about. It is only needed to be sure where the name of a
    folder ends, when that name has a comma in it.
    """
    if language() == ENGLISH or not text:
        return text
    head, pieces = _read(text, _folders_of(path))
    if not any(isinstance(piece, _Known) for piece in pieces):
        return isolate_in_rtl(text)
    said = tr(", ").join(
        piece.text() if isinstance(piece, _Known) else _as_it_is(piece) for piece in pieces
    )
    return tr("kept: {reasons}").format(reasons=said) if head else said


def member_reason(member: MemberInfo | FileExplanation) -> str:
    """Why ``member`` is kept, removed or left open. What a person wrote stays as they wrote it."""
    if member.decided_by == "user":
        return isolate_in_rtl(member.reason) if member.reason else ""
    return reason_text(member.reason, member.path)


def unknown_parts(text: str, path: PurePath | None = None) -> tuple[str, ...]:
    """The pieces of a reason that would stay in English."""
    _, pieces = _read(text, _folders_of(path))
    return tuple(piece for piece in pieces if isinstance(piece, str))


def _as_it_is(piece: str) -> str:
    return isolate(piece) if is_right_to_left() else piece


def _folders_of(path: PurePath | None) -> frozenset[str]:
    """What the folders above ``path`` may be called in a reason."""
    if path is None:
        return frozenset()
    parts = path.parent.parts
    return frozenset(parts) | {part.strip("/\\") for part in parts}


# --- taking a reason apart ---------------------------------------------------------------


@lru_cache(maxsize=2048)
def _read(text: str, folders: frozenset[str]) -> tuple[bool, tuple[_Piece, ...]]:
    """Whether ``text`` starts with ``kept:``, and its pieces."""
    if not text:
        return False, ()
    for wording in _SENTENCES:
        if (whole := wording.read(text)) is not None:
            return False, (whole,)
    kept = text.startswith(_KEPT)
    return kept, _cut(text.removeprefix(_KEPT) if kept else text, folders)


# What a way of cutting a text costs: its unknown pieces first, then the commas in folders.
_UNKNOWN = 10_000


def _cut(text: str, folders: frozenset[str]) -> tuple[_Piece, ...]:
    """The pieces between the commas of ``text``, joined to parts so that the least is unknown."""
    tokens = text.split(_COMMA)
    in_folder = _folder_pieces(tokens, folders)
    end = len(tokens)
    best: list[tuple[int, _Piece, int]] = [(0, "", end)] * (end + 1)
    for start in reversed(range(end)):
        rest = best[start + 1][0]
        best[start] = (_UNKNOWN + rest, tokens[start], start + 1)
        for stop, known, cost in _pieces_at(tokens, start, in_folder):
            if cost + best[stop][0] < best[start][0]:
                best[start] = (cost + best[stop][0], known, stop)
    pieces: list[_Piece] = []
    at = 0
    while at < end:
        _, piece, at = best[at]
        if isinstance(piece, str) and pieces and isinstance(pieces[-1], str):
            pieces[-1] += _COMMA + piece  # neighbours that are not known stay one text
        else:
            pieces.append(piece)
    return tuple(pieces)


_FolderPieces = Mapping[int, list[tuple[int, _Known, int]]]


def _pieces_at(
    tokens: list[str], start: int, in_folder: _FolderPieces
) -> Iterator[tuple[int, _Known, int]]:
    """Every known part that begins at ``start``: where it stops, the part, and its cost."""
    for stop in range(start + 1, min(len(tokens), start + _MOST_COMMAS) + 1):
        text = _COMMA.join(tokens[start:stop])
        known = next((k for wording in _PARTS if (k := wording.read(text)) is not None), None)
        if known is not None:
            yield stop, known, 0
    yield from in_folder.get(start, ())


def _folder_pieces(tokens: list[str], folders: frozenset[str]) -> _FolderPieces:
    """The parts that name a folder, by where they begin.

    When one of them names a folder of ``folders``, those that do not are no folders at all.
    Without that help a name goes on over a comma only when what follows is not known.
    """
    found: dict[int, list[tuple[int, _Known, int]]] = {}
    sure: dict[int, list[tuple[int, _Known, int]]] = {}
    for start, token in enumerate(tokens):
        if not token.startswith("in "):
            continue
        for stop in range(start + 1, len(tokens) + 1):
            text = _COMMA.join(tokens[start:stop])
            for wording in _FOLDERS:
                if (known := wording.read(text)) is None:
                    continue
                name = known.values["folder"]
                found.setdefault(start, []).append((stop, known, name.count(_COMMA)))
                if name in folders:
                    sure.setdefault(start, []).append((stop, known, 0))
    return sure or found
