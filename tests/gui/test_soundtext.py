"""How the window reads the library's sentences on sound files, held against the library."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mediasift import api
from mediasift.api import (
    AUDIO_TAGS,
    EXACT,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VOICE_NOTE,
    MemberInfo,
)
from mediasift.core.types import MatchKind
from mediasift.gui.compare.video import role_text
from mediasift.gui.phone.service import match_note
from mediasift.gui.soundtext import (
    SoundMatch,
    match_text,
    open_question,
    read_match,
    song_name,
    sound_line,
)
from mediasift.match import decisions

WHEN = datetime(2024, 1, 1, tzinfo=UTC)


def member(file_id: int = 1, **kw: Any) -> MemberInfo:
    return MemberInfo(file_id, Path(f"s{file_id}.mp3"), 10, WHEN, "audio", 1, **kw)


def noted(kind: MatchKind = MatchKind.SIMILAR_AUDIO, **evidence: object) -> MemberInfo:
    """A member with the note the library itself writes for ``evidence``."""
    whole = {"ber": 0.02, "coverage": 1.0, "centre_coverage": 1.0, "offset": 0.0}
    note = api._sound_note(kind, whole | evidence, centre=False)
    offset = evidence.get("offset", 0.0)
    assert isinstance(offset, float)
    return member(match_note=note, offset=offset)


@pytest.mark.parametrize("offset", [1.337, -0.7, 12.34, 0.1, 0.099, 0.04, 0.0, -0.1])
def test_an_offset_is_told_as_the_library_tells_it(offset: float) -> None:
    """And one nobody hears is not told at all."""
    one = noted(offset=offset)
    told = re.findall(r"starts .* s (?:later|earlier)", one.match_note)
    assert re.findall(r"starts .* s (?:later|earlier)", match_text(SIMILAR_AUDIO, one)[0]) == told
    assert bool(told) == (abs(offset) >= 0.1)


def test_nothing_is_read_from_the_note_of_the_centre() -> None:
    assert read_match(member(centre=True, match_note="nearly the same sound")) == SoundMatch()


def test_what_is_missing_on_either_side_is_read_too() -> None:
    found = read_match(noted(coverage=0.8, centre_coverage=0.6))
    assert (found.has, found.extra) == (60, 20)


def test_a_close_match_stands_out_before_and_after_a_suggestion_until_the_user_decides() -> None:
    close = noted(ber=0.2)
    text, stands_out = match_text(SIMILAR_AUDIO, close)
    assert text.startswith("Nearly the same sound") and stands_out
    assert open_question(SIMILAR_AUDIO, close) == decisions.CLOSE_CALL_REASON
    suggested = member(decision="undecided", reason=decisions.MORE_SOUND_REASON)
    assert open_question(VOICE_NOTE, suggested) == decisions.MORE_SOUND_REASON
    decided = member(decision="keep", decided_by="user", match_note=close.match_note)
    assert open_question(SIMILAR_AUDIO, decided) is None
    assert open_question(SIMILAR_AUDIO, noted()) is None  # a plain copy asks nothing
    assert open_question(EXACT, close) is None


def test_files_that_share_only_their_tags_say_so() -> None:
    text, stands_out = match_text(AUDIO_TAGS, noted(MatchKind.AUDIO_TAGS))
    assert "not compared" in text and not stands_out
    text, stands_out = match_text(AUDIO_TAGS, noted(MatchKind.AUDIO_TAGS, different_length=True))
    assert "not the same recording" in text and stands_out


def test_a_line_for_each_file() -> None:
    song = member(duration=185.0, audio_codec="mp3", bitrate=320_000)
    assert sound_line(song) == "3:05 · MP3 320 kbit/s"
    assert sound_line(member()) == "—"


def test_the_songs_name_comes_from_whichever_file_has_it() -> None:
    assert song_name([member(1), member(2, artist="A", title="T")]) == "A – T"
    assert song_name([member(1, title="T")]) == "T"
    assert song_name([member(1)]) == ""


def test_the_phone_is_told_how_a_file_matched_in_the_words_of_the_window() -> None:
    sound, video = noted(offset=1.5), member(by_sound=True, match_note="same sound")
    assert match_note(SIMILAR_AUDIO, sound) == match_text(SIMILAR_AUDIO, sound)[0]
    assert match_note(SIMILAR_VIDEO, video) == role_text(SIMILAR_VIDEO, video)[0]
    assert match_note(EXACT, member()) == ""  # copies need no explanation
