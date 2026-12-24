"""The words of a line that says how many, so that one file is not "1 files"."""

from __future__ import annotations


def either(number: int, one: str, other: str) -> str:
    """``one`` for exactly one, ``other`` for every other number: a noun or a verb."""
    return one if number == 1 else other


def counted(number: int, one: str, other: str | None = None) -> str:
    """The number with its noun: "1 file", "0 files", "2 copies" (``other`` when not plain s)."""
    return f"{number} {either(number, one, other or f'{one}s')}"
