"""Keeping paths, names and numbers whole inside right-to-left text.

The Unicode bidi algorithm orders the pieces of a line by the direction of their letters. A
path such as ``/home/sara/2024/a.jpg`` set in an Arabic sentence loses its shape: the leading
slash and the digits are neutral or weak, so they drift to the wrong side and the separators
move. Wrapping the value in FIRST STRONG ISOLATE ... POP DIRECTIONAL ISOLATE (U+2068 ...
U+2069) makes the bidi algorithm treat it as one block, laid out in its own direction, while
the sentence around it keeps its order. The two marks are invisible.
"""

from __future__ import annotations

FSI = "\u2068"  # FIRST STRONG ISOLATE: direction from the first strong letter inside
LRI = "\u2066"  # LEFT-TO-RIGHT ISOLATE: always left to right inside
PDI = "\u2069"  # POP DIRECTIONAL ISOLATE: ends either
RLM = "\u200f"  # RIGHT-TO-LEFT MARK: an invisible right-to-left letter


def isolate(value: object) -> str:
    """``value`` as text that the bidi algorithm keeps in one piece."""
    return f"{FSI}{value}{PDI}"


def isolate_left_to_right(value: object) -> str:
    """``value`` kept in one piece and always laid out left to right, such as ``4000 × 3000``."""
    return f"{LRI}{value}{PDI}"


def isolate_right_to_left_line(value: object) -> str:
    """``value`` kept in one piece, on a line that reads right to left.

    Qt lays out a plain text in the direction of its first strong letter, ignoring the
    widget's. A path alone in a label would then sit on the left of a right-to-left window;
    the mark in front makes the line right to left, the isolate keeps the path whole.
    """
    return f"{RLM}{FSI}{value}{PDI}"


def strip_isolates(text: str) -> str:
    """``text`` without the invisible bidi marks, for comparing what people read."""
    for mark in (FSI, LRI, PDI, RLM):
        text = text.replace(mark, "")
    return text
