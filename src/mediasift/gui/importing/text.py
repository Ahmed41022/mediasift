"""The words of the Import page, as plain functions of the plan and the outcome.

Nothing here touches Qt widgets, so the wording can be tested without a window.
"""

from __future__ import annotations

from mediasift.api import DONE, ImportFile, ImportInfo, ImportPlanInfo, OrganizeRefusal
from mediasift.gui.common import human_size
from mediasift.gui.i18n import tr
from mediasift.gui.review import result_state_title

NOT_WALKED = "library_folder"  # the plan's code for a library folder found inside the source

_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def date_text(file: ImportFile) -> str:
    """The date a file is filed by: the day alone when no time of day is known."""
    return file.date.date().isoformat() if file.date_only else file.date.strftime(_DATE_FORMAT)


def notes_of(file: ImportFile) -> list[str]:
    """What deserves a second look, in words: a date the file name contradicts, a changed name."""
    notes = []
    if file.date_conflict:
        notes.append(tr("Date conflict: {detail}", detail=file.date_conflict))
    notes.extend(tr("Name changed: {detail}", detail=change) for change in file.changes)
    return notes


def refusals(plan: ImportPlanInfo) -> list[OrganizeRefusal]:
    """What will not be copied for a reason of its own, apart from folders not walked."""
    return [r for r in plan.refused if r.code != NOT_WALKED]


def not_walked(plan: ImportPlanInfo) -> list[OrganizeRefusal]:
    """Folders of the library inside the source: left out, not looked into."""
    return [r for r in plan.refused if r.code == NOT_WALKED]


def known_counts(plan: ImportPlanInfo) -> tuple[int, int]:
    """How many files are in the library already, and how many repeat another file of the source."""
    in_library = sum(1 for k in plan.known if k.code == "in_library")
    return in_library, len(plan.known) - in_library


def plan_summary(plan: ImportPlanInfo, size: int) -> str:
    """How many files are new and how big, and what is left out."""
    in_library, repeats = known_counts(plan)
    if not plan.files:
        return tr(
            "Nothing new to import. Already in the library: {known}; repeated in the source: "
            "{repeats}; not copied: {refused}.",
            known=in_library,
            repeats=repeats,
            refused=len(plan.refused),
        )
    return tr(
        "New files: {count} ({size}); already in the library: {known}; repeated in the "
        "source: {repeats}; not copied: {refused}.",
        count=len(plan.files),
        size=human_size(size),
        known=in_library,
        repeats=repeats,
        refused=len(plan.refused),
    )


def left_out_text(plan: ImportPlanInfo, limit: int) -> str:
    """The known content, the folders not walked and the refusals, for the list under the table."""
    lines = []
    for known in plan.known:
        if known.code == "in_library":
            lines.append(
                tr(
                    "{path}: already in the library as {match}",
                    path=known.source,
                    match=known.match,
                )
            )
        else:
            lines.append(
                tr("{path}: same content as {match}", path=known.source, match=known.match)
            )
    for folder in not_walked(plan):
        lines.append(
            tr("{subject}: not looked into, {detail}", subject=folder.path, detail=folder.message)
        )
    for refusal in refusals(plan):
        lines.append(tr("{subject}: {detail}", subject=refusal.path, detail=refusal.message))
    shown = lines[:limit]
    if len(lines) > limit:
        shown.append(tr("and {count} more {count:file|files}", count=len(lines) - limit))
    return "\n".join(shown)


def confirmation_text(plan: ImportPlanInfo, size: int) -> str:
    """The question before copying: how many files, how big, where to, and that undo exists."""
    return tr(
        "Copy {count} new {count:file|files} ({size}) from {source} into {folder}? "
        "Every copy is checked and logged first, nothing is overwritten, and the "
        "source is not changed. The History page can take the {count:copy|copies} "
        "back.",
        count=len(plan.files),
        size=human_size(size),
        source=plan.source,
        folder=plan.target,
    )


def describe_result(info: ImportInfo, folder: str) -> str:
    """What was copied, what stopped it, and how to take it back."""
    copied = info.count(DONE)
    lines = [
        tr(
            "Copied {done} of {total} {total:file|files} into {folder}.",
            done=copied,
            total=len(info.results),
            folder=folder,
        )
    ]
    if info.stopped:
        lines.append(tr("The import stopped: {reason}", reason=info.stopped))
    if info.not_reached:
        lines.append(
            tr(
                "{count} {count:file|files} {count:was|were} not reached. Preview "
                "and import again to go on.",
                count=info.not_reached,
            )
        )
    others = [r for r in info.results if r.state != DONE]
    if others:
        lines.append(
            tr("{count} {count:file|files} {count:was|were} not copied:", count=len(others))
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
    if info.session_id is not None and copied:
        lines.append(
            tr(
                "To take the copies back, open the History page and press Undo for session "
                "{number}. The source is not touched.",
                number=info.session_id,
            )
        )
    return "\n".join(lines)
