"""``mediasift organize`` and ``mediasift dates``: file media into dated folders, safely.

Organizing moves files to ``<target>/<path from a template>``. Like ``apply`` it is a dry run
unless ``--yes`` is given, every move is logged first, and ``mediasift undo`` puts the files
back where they were.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import click

from mediasift.api import (
    DONE,
    MEDIA_TYPES,
    ORGANIZE_TEMPLATE,
    ExitCode,
    JobCancelled,
    Library,
    OrganizeFile,
    OrganizeInfo,
    OrganizePlanInfo,
    OrganizeRefusal,
)
from mediasift.cli.actions import print_problems, result_json
from mediasift.cli.common import Leaf, emit_json, env_of, finish, iso, open_library, out, say, show
from mediasift.cli.progress import job_context
from mediasift.cli.wording import counted, either

SHOWN_FILES = 50


def date_text(file: OrganizeFile) -> str:
    """The date a file is organized by, as the plan wrote it: a day alone when no time is known."""
    return file.date.date().isoformat() if file.date_only else iso(file.date).replace("T", " ")


def file_json(file: OrganizeFile) -> dict[str, Any]:
    return {
        "id": file.file_id,
        "path": show(file.path),
        "destination": show(file.destination),
        "in_place": file.in_place,
        "date": date_text(file),
        "date_only": file.date_only,
        "date_source": file.date_source,
        "date_conflict": file.date_conflict,
        "changes": list(file.changes),
        "note": file.note,
    }


def refusal_json(refusal: OrganizeRefusal) -> dict[str, Any]:
    return {
        "id": refusal.file_id,
        "path": show(refusal.path),
        "code": refusal.code,
        "message": refusal.message,
    }


def folder_count(moves: Iterable[OrganizeFile]) -> int:
    """How many different folders the moved files end up in."""
    return len({os.path.normcase(str(move.destination.parent)) for move in moves})


def summary_json(plan: OrganizePlanInfo) -> dict[str, int]:
    return {
        "files": len(plan.moves),
        "in_place": len(plan.in_place),
        "folders": folder_count(plan.moves),
        "refused": len(plan.refused),
    }


def plan_json(plan: OrganizePlanInfo) -> dict[str, Any]:
    return {
        "target": show(plan.target),
        "template": plan.template,
        "summary": summary_json(plan),
        "files": [file_json(file) for file in plan.files],
        "refused": [refusal_json(refusal) for refusal in plan.refused],
    }


def print_move(file: OrganizeFile) -> None:
    """One move, then what is worth a second look: a date the name contradicts, a new name."""
    out(f"  {show(file.path)} -> {show(file.destination)}")
    out(f"      date {date_text(file)} (from {file.date_source})")
    if file.date_conflict:
        out(f"      CONFLICT: {file.date_conflict}")
    for change in file.changes:
        out(f"      NAME CHANGED: {change}")
    if file.note:
        out(f"      note: {file.note}")


def print_plan(plan: OrganizePlanInfo) -> None:
    moves = plan.moves
    out(f"Target: {show(plan.target)}")
    out(f"Template: {plan.template}")
    for move in moves[:SHOWN_FILES]:
        print_move(move)
    if len(moves) > SHOWN_FILES:
        out(f"  ... and {len(moves) - SHOWN_FILES} more (use --json for all)")
    if plan.in_place:
        are = either(len(plan.in_place), "is", "are")
        out(f"{counted(len(plan.in_place), 'file')} {are} in place already:")
        for file in plan.in_place[:SHOWN_FILES]:
            out(f"  {show(file.path)}")
        if len(plan.in_place) > SHOWN_FILES:
            out(f"  ... and {len(plan.in_place) - SHOWN_FILES} more")
    if plan.refused:
        out(f"{counted(len(plan.refused), 'file')} will not be moved:")
        for refusal in plan.refused[:SHOWN_FILES]:
            out(f"  {show(refusal.path)}: {refusal.message} ({refusal.code})")
        if len(plan.refused) > SHOWN_FILES:
            out(f"  ... and {len(plan.refused) - SHOWN_FILES} more")
    out(
        f"{counted(len(moves), 'file')} would move into "
        f"{counted(folder_count(moves), 'folder')}; "
        f"{len(plan.in_place)} in place, {len(plan.refused)} refused."
    )


def outcome_json(applied: OrganizeInfo) -> dict[str, Any]:
    """What happened, for the JSON of a command that moved files."""
    return {
        "session": applied.session_id,
        "state": applied.state,
        "copied": applied.copied,
        "results": [result_json(r) for r in applied.results],
        "problems": list(applied.problems),
    }


def print_outcome(info: OrganizeInfo) -> None:
    out(
        f"Moved {info.count(DONE)} of {counted(len(info.results), 'file')} "
        f"(session {info.session_id})."
    )
    if info.copied:
        say(
            f"{counted(info.copied, 'file')} went to another drive: copied and checked, "
            "the original is in quarantine."
        )
    print_problems(info.results, info.problems)
    if info.count(DONE):
        say("Run `mediasift undo` to put them back where they were.")


@click.command(cls=Leaf)
@click.argument("target", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--template",
    default=ORGANIZE_TEMPLATE,
    show_default=True,
    help="Where a file goes below TARGET, e.g. {year}/{month:02}/{name}{ext}.",
)
@click.option("--root", "roots", type=int, multiple=True, metavar="N", help="Only this folder id.")
@click.option(
    "--type",
    "media_types",
    type=click.Choice(MEDIA_TYPES),
    multiple=True,
    help="Only this kind of media (repeat for several).",
)
@click.option("--yes", is_flag=True, help="Move the files. Without it nothing changes.")
def organize(
    target: Path, template: str, roots: tuple[int, ...], media_types: tuple[str, ...], yes: bool
) -> None:
    """Show where files would go (a dry run), or with --yes, move them.

    TARGET is a folder inside one of your folders; it need not exist yet. Files of every
    enabled folder (or the --root ones) are moved to TARGET/<template>, named from the date
    they were taken. Names are made safe for Windows and Linux, and a name already taken gets
    a number. Nothing is overwritten or deleted; undo with ``mediasift undo``.
    """
    chosen_roots = list(roots) or None
    chosen_types = list(media_types) or None
    applied: OrganizeInfo | None = None
    try:
        with open_library() as library, job_context() as job:
            if yes:
                plan, applied = library.organize(target, template, chosen_roots, chosen_types, job)
            else:
                plan = library.organize_plan(target, template, chosen_roots, chosen_types, job)
    except JobCancelled:
        if env_of().json:
            emit_json("organize", {"cancelled": True})
        say("Cancelled. What was moved is logged; run `mediasift undo` to put it back.")
        finish(int(ExitCode.CANCELLED))
        return
    if env_of().json:
        payload: dict[str, Any] = {"dry_run": not yes, "plan": plan_json(plan)}
        if applied is not None:
            payload |= outcome_json(applied)
        emit_json("organize", payload)
    elif applied is None:
        print_plan(plan)
        if plan.moves:
            say("Nothing was changed. Run again with --yes to move the files.")
    else:
        print_outcome(applied)
    if applied is not None and applied.count(DONE) < len(applied.results):
        finish(int(ExitCode.PARTIAL))


# --- dates ----------------------------------------------------------------------------


def date_answers(library: Library, files: Iterable[Path]) -> list[dict[str, Any]]:
    """For each file the date organizing would use, or why it has none."""
    answers: list[dict[str, Any]] = []
    for found in library.file_dates(files):
        if found.date is None or found.date_source is None:
            answers.append({"path": show(found.path), "error": found.problem or "no date"})
            continue
        day = found.date.date().isoformat()
        answers.append(
            {
                "path": show(found.path),
                "date": day if found.date_only else iso(found.date).replace("T", " "),
                "date_only": found.date_only,
                "date_source": found.date_source,
                "date_conflict": found.date_conflict,
            }
        )
    return answers


@click.command(cls=Leaf)
@click.argument("files", nargs=-1, required=True, type=click.Path(dir_okay=False, path_type=Path))
def dates(files: tuple[Path, ...]) -> None:
    """Show the date organizing would use for each FILE, where it comes from, and conflicts.

    The files must be scanned. The source is exif or container (read from the file), filename,
    or modified (the file's own time, the last resort). A conflict means the file name says
    another day than the metadata does; check those before organizing.
    """
    with open_library() as library:
        answers = date_answers(library, files)
    missing = sum(1 for answer in answers if "error" in answer)
    if env_of().json:
        emit_json("dates", {"files": answers})
    for answer in () if env_of().json else answers:
        if "error" in answer:
            out(f"{answer['path']}: no date ({answer['error']})")
            continue
        out(f"{answer['path']}: {answer['date']} (from {answer['date_source']})")
        if answer["date_conflict"]:
            out(f"    CONFLICT: {answer['date_conflict']}")
    if missing:
        finish(int(ExitCode.PARTIAL))
