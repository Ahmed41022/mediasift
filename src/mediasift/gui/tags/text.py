"""The words of the Tags page, as plain functions of the report, the fixes and the outcome.

The command line says the same things (``cli/music.py``). Why a file cannot be fixed is told
by its code, not by the library's English message, so that it is said in the language in use.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence

from mediasift.api import (
    DONE,
    SIMILAR_AUDIO,
    OrganizeRefusal,
    SpellingGroup,
    TagFixInfo,
    TagFixPlanInfo,
    TaggedFile,
    TagReportInfo,
    TrackProblem,
)
from mediasift.gui.common import no_ffmpeg_text
from mediasift.gui.i18n import is_right_to_left, isolate_in_rtl, isolate_left_to_right, tr

SHOWN_LINES = 20
"""Names listed under each heading of the report; the rest is a count."""


def tag_title(name: str) -> str:
    """The name of a tag that can be fixed, in words."""
    titles = {
        "artist": tr("Artist"),
        "album": tr("Album"),
        "title": tr("Title"),
        "album_artist": tr("Album artist"),
        "genre": tr("Genre"),
    }
    return titles.get(name, name.replace("_", " "))


def why_fix_text(reason: str, before: str, after: str) -> str:
    """Why this new text is proposed."""
    titles = {
        "encoding": tr("The text was read in the wrong character set"),
        "spelling": tr("Other files write the same name this way"),
    }
    text = titles.get(reason, reason)
    if unicodedata.normalize("NFC", before) == unicodedata.normalize("NFC", after):
        return text + " · " + tr("it looks the same, but is stored in another form")
    return text


def refusal_text(code: str | None, message: str) -> str:
    """Why the tags of a file stay as they were; the library's own words for a code that is
    not known here."""
    titles = {
        "unsupported": tr("the tags of this kind of file cannot be changed safely"),
        "hard_link": tr("the file has other names (hard links), which would keep the old tags"),
        "no_change": tr("the file has these tags already"),
        "bad_text": tr("this text cannot be written into a tag"),
        "not_faithful": tr("a copy with the new tags would not be the same otherwise"),
        "sound_changed": tr("a copy with the new tags would not have the same sound"),
        "cover_changed": tr("a copy with the new tags would not have the same cover"),
        "length_changed": tr("a copy with the new tags would not have the same length"),
        "chapters_changed": tr("a copy with the new tags would not have the same chapters"),
        "tags_lost": tr("other tags of the file would be lost"),
        "not_written": tr("the new tags could not be written"),
        "unreadable": tr("the file is broken or cannot be read"),
        "changed": tr("the file has changed since the last scan: scan again"),
        "content_changed": tr("the file has changed since the last scan: scan again"),
        "unknown_file": tr("the file is not in the library any more"),
        "missing": tr("the file is not there any more"),
        "disk_full": tr("there is not enough free space on the drive"),
        "root_disabled": tr("the folder is switched off in the library"),
        "root_read_only": tr("the folder is read-only"),
        "file_read_only": tr("the file is read-only"),
        "is_placeholder": tr("the file is only in the cloud, not on this drive"),
        "unavailable": tr("FFmpeg cannot be used"),
    }
    return titles.get(code or "", message or code or "")


# --- the report ---------------------------------------------------------------------------


def _listed(heading: str, lines: Sequence[str]) -> list[str]:
    """A heading and its first lines; nothing at all when there are none."""
    if not lines:
        return []
    shown = [heading, *(f"    {line}" for line in lines[:SHOWN_LINES])]
    if len(lines) > SHOWN_LINES:
        shown.append("    " + tr("and {count} more", count=len(lines) - SHOWN_LINES))
    return shown


def _names(files: Sequence[TaggedFile]) -> list[str]:
    return [isolate_in_rtl(file.path) for file in files]


def spelling_line(group: SpellingGroup) -> str:
    """One name in all its spellings, each with the number of files that use it."""
    names = tr(", ").join(
        isolate_in_rtl(f'"{spelling.text}" ({spelling.files})') for spelling in group.spellings
    )
    end = (
        tr("one folder when music is organized")
        if group.merged
        else tr("separate folders when music is organized")
    )
    return f"{tag_title(group.field)}: {names} · {end}"


def _numbers(text: str) -> str:
    """Ranges such as ``3, 6–8`` read left to right in an Arabic sentence too."""
    return isolate_left_to_right(text) if is_right_to_left() else text


def track_line(album: TrackProblem) -> str:
    """An album whose track numbers have gaps or repeat."""
    parts = [f"{album.album_artist} – {album.album}"]
    if album.disc is not None:
        parts.append(tr("disc {number}", number=album.disc))
    if album.missing:
        gaps = ", ".join(f"{a}" if a == b else f"{a}–{b}" for a, b in album.missing)
        parts.append(tr("missing: {numbers}", numbers=_numbers(gaps)))
    if album.repeated:
        twice = ", ".join(map(str, album.repeated))
        parts.append(tr("more than once: {numbers}", numbers=_numbers(twice)))
    return " · ".join(parts)


def report_text(report: TagReportInfo) -> str:
    """What organizing the music would stumble on, longest lists cut short."""
    lines: list[str] = []
    if report.unavailable_reason is not None:
        lines.append(no_ffmpeg_text(report.unavailable_reason, SIMILAR_AUDIO))
    if report.untagged:
        lines.append(
            tr(
                "Without artist, album and title (voice notes, recordings): {count}. Organize "
                "leaves them where they are.",
                count=len(report.untagged),
            )
        )
    if report.unavailable_reason is None:
        heading = tr("Sound files that could not be read: {count}", count=len(report.unread))
        lines += _listed(heading, _names(report.unread))
    lines += _listed(
        tr("Songs without a title: {count}", count=len(report.without_title)),
        _names(report.without_title),
    )
    lines += _listed(
        tr("Songs without an artist: {count}", count=len(report.without_artist)),
        _names(report.without_artist),
    )
    lines += _listed(
        tr("Songs without an album: {count}", count=len(report.without_album)),
        _names(report.without_album),
    )
    lines += _listed(
        tr("Songs without a track number: {count}", count=len(report.without_track)),
        _names(report.without_track),
    )
    lines += _listed(
        tr("Names written in more than one way: {count}", count=len(report.spellings)),
        [spelling_line(group) for group in report.spellings],
    )
    # One song of an album is not an album with gaps.
    albums = [album for album in report.tracks if album.files > 1]
    lines += _listed(
        tr("Albums with missing or repeated track numbers: {count}", count=len(albums)),
        [track_line(album) for album in albums],
    )
    return "\n".join(lines) or tr("Nothing is missing or uneven in the tags.")


# --- the fixes ------------------------------------------------------------------------------


def _left_as_they_are(refused: Sequence[tuple[object, str | None, str]]) -> list[str]:
    lines = [
        tr("{subject}: {detail}", subject=path, detail=refusal_text(code, message))
        for path, code, message in refused
    ]
    return _listed(tr("Left as they are: {count}", count=len(lines)), lines)


def refused_text(refused: Sequence[OrganizeRefusal]) -> str:
    """The files, and read-only folders, known already not to be fixable."""
    return "\n".join(_left_as_they_are([(r.path, r.code, r.message) for r in refused]))


def plan_text(plan: TagFixPlanInfo, files: int) -> str:
    """How many fixes there are to choose from, above the table."""
    lines = [
        tr(
            "Sound files looked at: {files}; files with a proposed fix: {count}.",
            files=files,
            count=len(plan.fixes),
        )
    ]
    if plan.fixes:
        lines.append(tr("Tick the fixes you want. Nothing is changed before that."))
    if any("spelling" in fix.reasons.values() for fix in plan.fixes):
        lines.append(tr("Where two spellings are used equally often, the one proposed is a guess."))
    return "\n".join(lines)


def confirmation_text(tags: int, files: int) -> str:
    return tr(
        "Change {tags} {tags:tag|tags} in {files} {files:file|files}? For each file "
        "a copy with the new tags is made and checked, then it takes the file's "
        "place. The {files:original goes|originals go} to the quarantine folder, and "
        "the History page can bring {files:it|them} back.",
        tags=tags,
        files=files,
    )


def outcome_text(info: TagFixInfo) -> str:
    """What was fixed, what was left as it was and why, and how to go back."""
    fixed = info.count(DONE)
    lines = [
        tr(
            "The tags of {done} of {total} {total:file|files} were fixed.",
            done=fixed,
            total=len(info.results) + info.not_reached,
        )
    ]
    if info.stopped:
        lines.append(tr("Stopped: {reason}", reason=info.stopped))
    if info.not_reached:
        lines.append(tr("Files that were not reached: {count}", count=info.not_reached))
    lines += _left_as_they_are(
        [(r.path, r.code, r.message) for r in info.results if r.state != DONE]
    )
    lines.extend(info.problems)
    if info.session_id is not None and fixed:
        lines.append(
            tr(
                "The originals are in the quarantine folder. To bring them back, open the "
                "History page and press Undo for session {number}.",
                number=info.session_id,
            )
        )
    return "\n".join(lines)
