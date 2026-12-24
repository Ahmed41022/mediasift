"""Strings people see in the window, and their translations.

The English text is the key: ``tr("Scan")``. A translation that is missing falls back to the
English text, so the window never shows a blank. Placeholders use ``{name}`` and are filled
from keyword arguments: ``tr("Version {version}", version="1.0")``.

A word that follows a number is written with both its forms, and the number picks one:
``tr("{count} {count:group|groups}", count=1)`` is "1 group". The first form is for exactly
one, the second for every other number, and one text may hold several such choices. Arabic
needs none, as its texts are written as "label: number".

In a right-to-left language every value put into a sentence is isolated (see ``bidi``): a
path, a size or an English error message inside Arabic text stays in one piece and in its
own order. A path or a size shown on its own, outside a sentence, goes through
``isolate_in_rtl`` for the same reason. Nothing changes in English.

This package does not import Qt: the layout direction is set by the window
(``main_window.use_language``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from mediasift.gui.i18n import ar, ar_reasons
from mediasift.gui.i18n.bidi import (
    isolate,
    isolate_left_to_right,
    isolate_right_to_left_line,
    strip_isolates,
)

__all__ = [
    "ARABIC",
    "ENGLISH",
    "RIGHT_TO_LEFT",
    "is_right_to_left",
    "isolate",
    "isolate_in_rtl",
    "isolate_left_to_right",
    "language",
    "language_name",
    "languages",
    "mark",
    "match_language",
    "register",
    "rule_title",
    "set_language",
    "strip_isolates",
    "tr",
    "tr_marked",
]

ENGLISH = "en"
ARABIC = "ar"
RIGHT_TO_LEFT = frozenset({"ar", "fa", "he", "ur"})

# Each language is offered under its own name, so people find theirs whatever is shown now.
_NAMES = {ENGLISH: "English", ARABIC: "العربية"}

# "{count:file|files}": the name of a number, the word for one, the word for the others.
_CHOICE = re.compile(r"\{(\w+):([^{}|]*)\|([^{}|]*)\}")

_catalogs: dict[str, Mapping[str, str]] = {ENGLISH: {}}
_rule_titles: Mapping[str, Mapping[str, str]] = {ARABIC: ar_reasons.RULE_TITLES}
_current = ENGLISH


def register(language: str, catalog: Mapping[str, str]) -> None:
    """Make a translation available. English needs none."""
    _catalogs[language] = dict(catalog)


def languages() -> tuple[str, ...]:
    """The languages that can be chosen, English first."""
    return (ENGLISH, *sorted(code for code in _catalogs if code != ENGLISH))


def language_name(code: str) -> str:
    """The name of a language in that language, as the language menu shows it."""
    return _NAMES.get(code, code)


def match_language(locale_name: str) -> str:
    """The language for a locale such as ``ar_EG`` or ``en-GB``: its own when translated."""
    code = locale_name.replace("-", "_").split("_")[0].strip().lower()
    return code if code in _catalogs else ENGLISH


def set_language(language: str) -> None:
    """Switch the language of strings made from now on."""
    global _current
    if language not in _catalogs:
        raise ValueError(f"no translation for {language!r}; known: {', '.join(languages())}")
    _current = language


def language() -> str:
    """The language in use."""
    return _current


def is_right_to_left(code: str | None = None) -> bool:
    """True when ``code`` (the current language by default) is written right to left."""
    return (code or _current) in RIGHT_TO_LEFT


def isolate_in_rtl(value: object) -> str:
    """``value`` as text, isolated on a right-to-left line when the language is right to left.

    For a path, a file name, a size or a time shown on its own (a table cell, a label, a
    line of a list): in a right-to-left layout its slashes, digits and units would otherwise
    be reordered, and a label holding only Latin text would align to the left.
    """
    return isolate_right_to_left_line(value) if is_right_to_left() else str(value)


def mark(text: str) -> str:
    """``text`` itself, marked as one that ``tr_marked`` translates later.

    For a table of texts made before the language is known. The tests find these texts by the
    call, as they find those of ``tr``, and ask for a translation of each.
    """
    return text


def _choose_words(template: str, values: Mapping[str, object]) -> str:
    """``template`` with each "{name:one|other}" replaced by the word that ``name`` asks for.

    Done before the values are filled in, as an isolated value can no longer be compared.
    """
    return _CHOICE.sub(lambda m: m[2] if str(values[m[1]]) == "1" else m[3], template)


def tr(text: str, /, **values: object) -> str:
    """``text`` in the current language, with ``values`` filled in."""
    return tr_marked(text, **values)


def tr_marked(text: str, /, **values: object) -> str:
    """As ``tr``, for a ``text`` that is not written in the call but was marked with ``mark``."""
    template = _catalogs.get(_current, {}).get(text) or text
    if not values:
        return template
    template = _choose_words(template, values)
    if is_right_to_left():
        values = {name: isolate(value) for name, value in values.items()}
    return template.format(**values)


def rule_title(code: str, title: str) -> str:
    """The name of a keeper rule by its stable ``code``; ``title``, the library's own, if unknown.

    By code and not by the English title, as rules of pictures and of videos share some titles.
    """
    return _rule_titles.get(_current, {}).get(code, title)


register(ARABIC, {**ar.CATALOG, **ar_reasons.CATALOG})
