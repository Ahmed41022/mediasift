"""What the window says about sound files: their format, how each matched, what to listen for.

The library explains a match (``MemberInfo.match_note``) and a suggestion
(``MemberInfo.reason``) in English sentences. The window needs facts out of them, such as
whether the match is a close one, and it says both sentences in its own language. So they are
read here, in one place; ``tests/gui/test_soundtext.py`` holds this reading against the
library's own wording. A sentence that is not known is shown as it is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from mediasift.api import AUDIO_TAGS, MemberInfo, bitrate_text, codec_text
from mediasift.gui.common import SOUND_KINDS, clock
from mediasift.gui.i18n import is_right_to_left, isolate_left_to_right, tr

_HAS = re.compile(r"\bhas (\d+)% of the compared one\b")
_EXTRA = re.compile(r"\b(\d+)% of it is not in the compared one\b")
_NEARLY = "nearly the same sound"
_OTHER_LENGTH = "the lengths differ a lot"
HEARD_OFFSET = 0.1
"""Seconds. The few hundredths of silence an encoder adds are nothing to tell people about."""


@dataclass(frozen=True, slots=True)
class SoundMatch:
    """How a sound file compares with the centre of its group.

    ``nearly``: not sure to be the same recording. ``has``: percent of the centre's sound this
    file holds, and ``extra``: percent of its own sound the centre lacks; None for (nearly)
    all and nothing.
    """

    nearly: bool = False
    has: int | None = None
    extra: int | None = None
    other_length: bool = False


def read_match(member: MemberInfo) -> SoundMatch:
    note = member.match_note
    if member.centre or not note:
        return SoundMatch()
    has, extra = _HAS.search(note), _EXTRA.search(note)
    return SoundMatch(
        note.startswith(_NEARLY),
        None if has is None else int(has[1]),
        None if extra is None else int(extra[1]),
        _OTHER_LENGTH in note,
    )


def match_text(kind: str, member: MemberInfo) -> tuple[str, bool]:
    """How ``member`` matched, for people, and whether it must stand out."""
    if kind == AUDIO_TAGS:
        if read_match(member).other_length:
            return tr("The lengths differ a lot: probably not the same recording"), True
        return tr("The same artist and title in the tags; the sound was not compared"), False
    if member.centre:
        return tr("The file the others were compared with"), False
    found = read_match(member)
    parts = [tr("Nearly the same sound") if found.nearly else tr("A copy: the same recording")]
    offset = member.offset or 0.0
    seconds = f"{abs(offset):.1f}"
    if offset >= HEARD_OFFSET:
        parts.append(tr("starts {seconds} s later", seconds=seconds))
    elif offset <= -HEARD_OFFSET:
        parts.append(tr("starts {seconds} s earlier", seconds=seconds))
    if found.has is not None:
        parts.append(tr("holds {percent}% of the compared file", percent=found.has))
    if found.extra is not None:
        parts.append(tr("{percent}% of it is not in the compared file", percent=found.extra))
    return " · ".join(parts), found.nearly or found.extra is not None


def reason_text(reason: str) -> str:
    """Why a sound file is kept or left open, in the language in use.

    The keeper's other reasons are the library's own words, in English, as everywhere.
    """
    known = {
        "kept: has sound the others lack": tr("kept: has sound the others lack"),
        "has sound the kept file lacks: check before removing": tr(
            "has sound the kept file lacks: check before removing"
        ),
        "may have sound the kept file lacks: check before removing": tr(
            "may have sound the kept file lacks: check before removing"
        ),
        "nearly the same sound: listen before deciding": tr(
            "nearly the same sound: listen before deciding"
        ),
        "same artist and title in the tags, sound not compared: listen before deciding": tr(
            "same artist and title in the tags, sound not compared: listen before deciding"
        ),
    }
    return known.get(reason, reason)


def open_question(kind: str, member: MemberInfo) -> str | None:
    """Why a file waits for a person to listen; None when nothing is left open.

    The suggestion's reason when there is one, else what the match itself says, so that a
    close match is pointed out before anybody pressed Suggest. The user's own decision ends it.
    """
    if kind not in SOUND_KINDS or kind == AUDIO_TAGS or member.decided_by == "user":
        return None
    if member.decision == "undecided" and member.reason:
        return reason_text(member.reason)
    if member.decision is None:
        found = read_match(member)
        if found.nearly:
            return tr("nearly the same sound: listen before deciding")
        if found.extra is not None:
            return tr("has sound the compared file lacks: check before removing")
    return None


def format_text(member: MemberInfo) -> str:
    """Codec and bit rate, ``MP3 320 kbit/s``; empty when neither is known."""
    parts = []
    if member.audio_codec:
        parts.append(codec_text(member.audio_codec))
    if member.bitrate:
        parts.append(bitrate_text(member.bitrate))
    text = " ".join(parts)
    return isolate_left_to_right(text) if text and is_right_to_left() else text


def sound_line(member: MemberInfo) -> str:
    """Length, format and bit rate of one file: ``3:05 · MP3 320 kbit/s``."""
    length = "—" if member.duration is None else clock(member.duration)
    return " · ".join(part for part in (length, format_text(member)) if part)


def song_name(members: tuple[MemberInfo, ...] | list[MemberInfo]) -> str:
    """``artist – title`` of the first of ``members`` whose tags say both, else one of them."""
    for member in members:
        if member.artist and member.title:
            return f"{member.artist} – {member.title}"
    return next((text for m in members if (text := m.title or m.artist)), "")
