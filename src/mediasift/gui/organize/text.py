"""The words of the Organize page, as plain functions of the plan and the outcome.

Nothing here touches Qt widgets, so the wording can be tested without a window.
"""

from __future__ import annotations

import os
from collections import Counter

from mediasift.api import DONE, OrganizeFile, OrganizeInfo, OrganizePlanInfo
from mediasift.gui.i18n import tr
from mediasift.gui.review import result_state_title

# The names a template can use, shown as a hint. The parser in ``organize.templates`` is the
# authority: it checks the template, this is only a reminder of what to type.
TEMPLATE_FIELDS = (
    "{year} {month:02} {day:02} {hour:02} {minute:02} {second:02} "
    "{name} {ext} {type} {make} {model} {camera} {root} {counter:03}"
)

MUSIC_FIELDS = (
    "{artist} {albumartist} {album} {title} {track:02} {disc} {genre} {release_year} "
    "{name} {ext} {root} {counter:03}"
)

_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def date_text(file: OrganizeFile) -> str:
    """The date a file is organized by: the day alone when no time of day is known."""
    return file.date.date().isoformat() if file.date_only else file.date.strftime(_DATE_FORMAT)


def source_title(source: str) -> str:
    """Where a date came from, in words."""
    titles = {
        "exif": tr("camera (EXIF)"),
        "container": tr("video or audio file"),
        "filename": tr("file name"),
        "modified": tr("modified time"),
    }
    return titles.get(source, source)


def notes_of(file: OrganizeFile) -> list[str]:
    """What deserves a second look, in words: a date the file name contradicts, a changed name.

    These are words, not a colour, so they show to everyone and in every theme.
    """
    notes = []
    if file.date_conflict:
        notes.append(tr("Date conflict: {detail}", detail=file.date_conflict))
    notes.extend(tr("Name changed: {detail}", detail=change) for change in file.changes)
    if file.note:
        notes.append(file.note)
    return notes


UNTAGGED, TAGS_UNREAD = "untagged", "tags_unread"
"""Why a music plan leaves a file alone, in the library's codes."""


def folder_count(files: tuple[OrganizeFile, ...]) -> int:
    """How many different folders the moved files end up in."""
    return len({os.path.normcase(str(file.destination.parent)) for file in files})


def plan_summary(plan: OrganizePlanInfo, folders: int) -> str:
    """How many files move, into how many folders (``folder_count``), and what stays."""
    moves = plan.moves
    if not moves:
        return tr("Nothing would move.")
    return tr(
        "Files to move: {count}; folders: {folders}; in place already: {in_place}; "
        "not moved: {refused}.",
        count=len(moves),
        folders=folders,
        in_place=len(plan.in_place),
        refused=len(plan.refused),
    )


def counted_refusals(plan: OrganizePlanInfo) -> list[str]:
    """A line with a count for reasons that thousands of sound files can share."""
    counts = Counter(refusal.code for refusal in plan.refused)
    lines = []
    if counts[UNTAGGED]:
        lines.append(
            tr(
                "Without artist, album and title (voice notes, recordings), so they stay: {count}",
                count=counts[UNTAGGED],
            )
        )
    if counts[TAGS_UNREAD]:
        lines.append(
            tr("Their tags could not be read, so they stay: {count}", count=counts[TAGS_UNREAD])
        )
    return lines


def left_out_text(plan: OrganizePlanInfo, limit: int) -> str:
    """The files that stay where they are, and why, for the list under the table."""
    counted = counted_refusals(plan)
    refused = [refusal for refusal in plan.refused if refusal.code not in (UNTAGGED, TAGS_UNREAD)]
    lines = []
    for file in plan.in_place[:limit]:
        lines.append(tr("{path}: in place already", path=file.path))
    for refusal in refused[: max(0, limit - len(lines))]:
        lines.append(tr("{subject}: {detail}", subject=refusal.path, detail=refusal.message))
    hidden = len(plan.in_place) + len(refused) - len(lines)
    if hidden > 0:
        lines.append(tr("and {count} more {count:file|files}", count=hidden))
    return "\n".join(counted + lines)


def leftovers_text(plan: OrganizePlanInfo) -> str:
    """How many folders keep covers, lyrics or playlists that belong to the songs that move."""
    if not plan.leftovers:
        return ""
    return tr(
        "Folders where covers, lyrics or playlists stay behind, as only the songs are moved: "
        "{count}",
        count=len(plan.leftovers),
    )


def confirmation_text(plan: OrganizePlanInfo) -> str:
    """The question before moving: how many files, where to, and that undo exists."""
    question = tr(
        "Move {count} {count:file|files} into {folder}? Every move is logged first, "
        "nothing is overwritten or deleted, and the History page can put the "
        "{count:file back where it was|files back where they were}.",
        count=len(plan.moves),
        folder=plan.target,
    )
    return "\n\n".join(text for text in (question, leftovers_text(plan)) if text)


def describe_result(info: OrganizeInfo, folder: str) -> str:
    """What moved, what was left alone and why, and how to bring it back."""
    moved = info.count(DONE)
    lines = [
        tr(
            "Moved {done} of {total} {total:file|files} into {folder}.",
            done=moved,
            total=len(info.results),
            folder=folder,
        )
    ]
    if info.copied:
        lines.append(
            tr(
                "{count} {count:file|files} went to another drive: {count:it "
                "was|they were} copied and checked, and the {count:original "
                "is|originals are} in the quarantine folder.",
                count=info.copied,
            )
        )
    others = [r for r in info.results if r.state != DONE]
    if others:
        lines.append(
            tr(
                "{count} {count:file|files} {count:was left where it is|were left where they are}:",
                count=len(others),
            )
        )
        for result in others:
            state = result_state_title(result.state)
            lines.append(
                tr(
                    "- {path}: {state}, {reason}",
                    path=result.path,
                    state=state,
                    reason=result.message or result.code or state,
                )
            )
    lines.extend(info.problems)
    if info.session_id is not None and moved:
        lines.append(
            tr(
                "To put the files back, open the History page and press Undo for session {number}.",
                number=info.session_id,
            )
        )
    return "\n".join(lines)
