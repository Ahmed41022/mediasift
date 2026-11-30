"""Strings people see in the window, and their translations.

The English text is the key: ``tr("Scan")``. A translation that is missing falls back to the
English text, so the window never shows a blank. Placeholders use ``{name}`` and are filled
from keyword arguments: ``tr("{count} groups", count=3)``.
"""

from __future__ import annotations

from collections.abc import Mapping

ENGLISH = "en"
RIGHT_TO_LEFT = frozenset({"ar", "fa", "he", "ur"})

_catalogs: dict[str, Mapping[str, str]] = {ENGLISH: {}}
_current = ENGLISH


def register(language: str, catalog: Mapping[str, str]) -> None:
    """Make a translation available. English needs none."""
    _catalogs[language] = dict(catalog)


def languages() -> tuple[str, ...]:
    """The languages that can be chosen, English first."""
    return (ENGLISH, *sorted(code for code in _catalogs if code != ENGLISH))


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


def tr(text: str, /, **values: object) -> str:
    """``text`` in the current language, with ``values`` filled in."""
    template = _catalogs.get(_current, {}).get(text) or text
    return template.format(**values) if values else template
