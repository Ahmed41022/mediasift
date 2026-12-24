"""Small helpers shared by the window's parts."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from mediasift.api import (
    AUDIO_KINDS,
    AUDIO_TAGS,
    BURST,
    EXACT,
    SIMILAR,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    VOICE_NOTE,
    JobCancelled,
    JobContext,
    Library,
    MediaSiftError,
    MemberInfo,
    ReaderError,
    clock_text,
    human_size,
    range_text,
)
from mediasift.gui.i18n import is_right_to_left, isolate_left_to_right, tr
from mediasift.gui.messages import error_text, library_text, system_text

__all__ = [
    "FFMPEG_KINDS",
    "SOUND_KINDS",
    "VIDEO_KINDS",
    "WARNING_STYLE",
    "centre_first",
    "clock",
    "describe_error",
    "find_button_text",
    "find_label",
    "find_work",
    "human_size",
    "kind_title",
    "no_ffmpeg_text",
    "one_search_text",
    "reader_problem",
    "time_range",
    "when",
]

VIDEO_KINDS = frozenset({SIMILAR_VIDEO, VIDEO_CLIP})
"""The kinds of group whose files are videos, played in the video compare view."""
SOUND_KINDS = frozenset(AUDIO_KINDS)
"""The kinds of group whose files are sound files, played in the A/B player."""
WARNING_STYLE = (
    "font-weight: bold; background: #fff1c2; color: #5c3b00; padding: 4px 6px; border-radius: 3px;"
)
"""As the panes mark a member that must be looked at: words in bold, not only a colour."""
FFMPEG_KINDS = VIDEO_KINDS | SOUND_KINDS
"""The kinds of group that need ffmpeg to be found and played."""

log = logging.getLogger(__name__)


def kind_title(kind: str) -> str:
    """The name people see for a kind of group."""
    titles = {
        EXACT: tr("Exact duplicates"),
        SIMILAR: tr("Similar pictures"),
        BURST: tr("Bursts"),
        SIMILAR_VIDEO: tr("Similar videos"),
        VIDEO_CLIP: tr("Clips"),
        SIMILAR_AUDIO: tr("Similar sounds"),
        VOICE_NOTE: tr("Voice notes"),
        AUDIO_TAGS: tr("Same tags"),
    }
    return titles.get(kind, kind)


def centre_first(members: tuple[MemberInfo, ...]) -> list[MemberInfo]:
    """The members with the one marked as the centre first, the rest in their stored order.

    Stored members are ordered by distance and one at distance 0 can come before the centre,
    so the centre is found by its mark (``MemberInfo.centre``), never by its place.
    """
    return sorted(members, key=lambda member: not member.centre)


def find_button_text(kind: str) -> str:
    """The name of the button that finds this kind of group, on the Overview and its page.

    One search finds the three kinds of sound group, so they share one button.
    """
    if kind in SOUND_KINDS:
        return tr("Find similar sounds")
    names = {
        EXACT: tr("Find duplicates"),
        SIMILAR: tr("Find similar pictures"),
        BURST: tr("Find bursts"),
        SIMILAR_VIDEO: tr("Find similar videos"),
        VIDEO_CLIP: tr("Find clips"),
    }
    return names.get(kind, names[EXACT])


def find_label(kind: str) -> str:
    """The job's name in the job panel while it finds this kind of group."""
    if kind in SOUND_KINDS:
        return tr("Finding similar sounds")
    labels = {
        EXACT: tr("Finding duplicates"),
        SIMILAR: tr("Finding similar pictures"),
        BURST: tr("Finding bursts"),
        SIMILAR_VIDEO: tr("Finding similar videos"),
        VIDEO_CLIP: tr("Finding clips"),
    }
    return labels.get(kind, labels[EXACT])


def find_work(kind: str) -> Callable[[Library, JobContext], object]:
    """The job that finds groups of ``kind``; its answer is the library's summary."""
    if kind in SOUND_KINDS:
        return lambda library, job: library.find_audio(job)
    searches: dict[str, Callable[[Library, JobContext], object]] = {
        EXACT: lambda library, job: library.find_exact(job),
        SIMILAR: lambda library, job: library.find_similar(job=job),
        BURST: lambda library, job: library.find_bursts(job),
        SIMILAR_VIDEO: lambda library, job: library.find_videos(job=job),
        VIDEO_CLIP: lambda library, job: library.find_clips(job),
    }
    return searches[kind]


def clock(seconds: float) -> str:
    """A time in a video or a sound (``0:07``), kept left to right inside any sentence.

    Times are digits and colons: in an Arabic line the bidi algorithm would otherwise be free
    to move the colon, and a range (``0:12–0:27``) could read backwards.
    """
    text = clock_text(seconds)
    return isolate_left_to_right(text) if is_right_to_left() else text


def time_range(start: float, end: float) -> str:
    """A part of a video (``0:12–0:27``), kept left to right, as ``clock`` is."""
    text = range_text(start, end)
    return isolate_left_to_right(text) if is_right_to_left() else text


def one_search_text() -> str:
    """Said wherever sound files are searched, as each page has the same Find button."""
    return tr("One search fills three pages: Similar sounds, Voice notes and Same tags.")


def no_ffmpeg_text(problem: str, kind: str = SIMILAR_VIDEO) -> str:
    """What a page of videos or sounds says when ffmpeg cannot be used, and what to do about it.

    The program, the site, the setting and the file are names typed as they are, so they are
    filled in rather than translated.
    """
    problem = library_text(problem)
    if kind in SOUND_KINDS:
        return tr(
            "Sound files cannot be read: {problem}. Install {program} ({site}, or your system's "
            "packages), or set {setting} and {other} in the library's {file}, then open the "
            "window again.",
            problem=problem,
            program="FFmpeg",
            site="ffmpeg.org",
            setting="[tools] ffmpeg",
            other="ffprobe",
            file="config.toml",
        )
    return tr(
        "Videos cannot be read: {problem}. Install {program} ({site}, or your system's "
        "packages), or set {setting} and {other} in the library's {file}, then open the "
        "window again.",
        problem=problem,
        program="FFmpeg",
        site="ffmpeg.org",
        setting="[tools] ffmpeg",
        other="ffprobe",
        file="config.toml",
    )


def reader_problem(kind: str) -> str | None:
    """Why a file cannot be read, in the language in use, by the reader's short code.

    The readers say it in English for the log; the window says it in its own language.
    None for a code it does not know, so the reader's own words are shown then.
    """
    reasons = {
        "unsupported": tr("this kind of file cannot be read"),
        "unavailable": tr("an optional library that reads this kind of file is not installed"),
        "corrupt": tr("the file is damaged"),
        "truncated": tr("the file is incomplete"),
        "empty": tr("the file is empty"),
        "io": tr("the file could not be read from the disk"),
        "too_large": tr("the picture is too large to open"),
        "timeout": tr("reading the file took too long"),
        "no_picture": tr("the file holds no picture"),
    }
    return reasons.get(kind)


def describe_error(error: BaseException) -> str:
    """One line for people. Expected errors say what happened; others also go to the log."""
    if isinstance(error, JobCancelled):
        return tr("Stopped.")
    if isinstance(error, ReaderError):
        if error.kind == "unavailable" and "ffmpeg" in str(error):
            return library_text(str(error))
        return reader_problem(error.kind) or str(error)
    if isinstance(error, MediaSiftError):
        return error_text(error)
    if isinstance(error, OSError) and (said := system_text(error)) is not None:
        log.warning("the system refused: %s", error)
        return said
    log.error("unexpected error in the window", exc_info=error)
    return tr("Unexpected error: {error}", error=error)


def when(value: str | datetime | None) -> str:
    """A time stamp as people read it, in local time, or a dash.

    The library stores its own times in UTC with the offset, so they are turned into this
    computer's local time. A time without an offset (a camera's clock) is shown as written.
    """
    if value is None:
        return "—"
    moment = value
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return value
    assert isinstance(moment, datetime)
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.strftime("%Y-%m-%d %H:%M")
