"""The words of the Organize page, as plain functions of the plan and the outcome.

Nothing here touches Qt widgets, so the wording can be tested without a window.
"""

from __future__ import annotations

import os

from mediasift.api import DONE, OrganizeFile, OrganizeInfo, OrganizePlanInfo
from mediasift.gui.i18n import tr
from mediasift.gui.review import result_state_title

# The names a template can use, shown as a hint. The parser in ``organize.templates`` is the
# authority: it checks the template, this is only a reminder of what to type.
TEMPLATE_FIELDS = (
    "{year} {month:02} {day:02} {hour:02} {minute:02} {second:02} "
    "{name} {ext} {type} {make} {model} {camera} {root} {counter:03}"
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


def folder_count(files: tuple[OrganizeFile, ...]) -> int:
    """How many different folders the moved files end up in."""
    return len({os.path.normcase(str(file.destination.parent)) for file in files})


def plan_summary(plan: OrganizePlanInfo) -> str:
    """How many files move, into how many folders, and what stays."""
    moves = plan.moves
    if not moves:
        return tr("Nothing would move.")
    return tr(
        "Files to move: {count}; folders: {folders}; in place already: {in_place}; "
        "not moved: {refused}.",
        count=len(moves),
        folders=folder_count(moves),
        in_place=len(plan.in_place),
        refused=len(plan.refused),
    )


def left_out_text(plan: OrganizePlanInfo, limit: int) -> str:
    """The files that stay where they are, and why, for the list under the table."""
    lines = []
    for file in plan.in_place[:limit]:
        lines.append(tr("{path}: in place already", path=file.path))
    for refusal in plan.refused[: max(0, limit - len(lines))]:
        lines.append(tr("{subject}: {detail}", subject=refusal.path, detail=refusal.message))
    hidden = len(plan.in_place) + len(plan.refused) - len(lines)
    if hidden > 0:
        lines.append(tr("and {count} more files", count=hidden))
    return "\n".join(lines)


def confirmation_text(plan: OrganizePlanInfo) -> str:
    """The question before moving: how many files, where to, and that undo exists."""
    return tr(
        "Move {count} files into {folder}? Every move is logged first, nothing is overwritten "
        "or deleted, and the History page can put the files back where they were.",
        count=len(plan.moves),
        folder=plan.target,
    )


def describe_result(info: OrganizeInfo, folder: str) -> str:
    """What moved, what was left alone and why, and how to bring it back."""
    moved = info.count(DONE)
    lines = [
        tr(
            "Moved {done} of {total} files into {folder}.",
            done=moved,
            total=len(info.results),
            folder=folder,
        )
    ]
    if info.copied:
        lines.append(
            tr(
                "{count} files went to another drive: they were copied and checked, and the "
                "originals are in the quarantine folder.",
                count=info.copied,
            )
        )
    others = [r for r in info.results if r.state != DONE]
    if others:
        lines.append(tr("{count} files were left where they are:", count=len(others)))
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
