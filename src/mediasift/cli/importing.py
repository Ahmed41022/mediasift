"""``mediasift import``: copy the new media of a card or folder into the library, safely.

Importing copies the files of SOURCE whose content the library does not hold yet to
``TARGET/<path from a template>``. Like ``organize`` it is a dry run unless ``--yes`` is
given. The source is only read, every copy is verified and logged first, and
``mediasift undo`` takes the copies back to the quarantine.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from mediasift.api import (
    DONE,
    MEDIA_TYPES,
    ORGANIZE_TEMPLATE,
    ExitCode,
    ImportFile,
    ImportInfo,
    ImportKnown,
    ImportPlanInfo,
    JobCancelled,
    OrganizeRefusal,
    human_size,
)
from mediasift.cli.actions import print_problems, result_json
from mediasift.cli.common import Leaf, emit_json, env_of, finish, iso, open_library, out, say, show
from mediasift.cli.progress import job_context
from mediasift.cli.wording import counted, either

SHOWN_FILES = 50

_KNOWN_WORDS = {
    "in_library": "already in the library as",
    "in_source": "same content as",
}
NOT_WALKED = "library_folder"


def date_text(file: ImportFile) -> str:
    """The date a file is filed by, as the plan wrote it: a day alone when no time is known."""
    return file.date.date().isoformat() if file.date_only else iso(file.date).replace("T", " ")


def size_of(path: Path) -> int:
    """A source file's size now; 0 when it cannot be read (the copy will say why)."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def total_size(plan: ImportPlanInfo) -> int:
    """The bytes the import would copy. Only the new files are looked at, never the rest."""
    return sum(size_of(file.source) for file in plan.files)


def not_walked(plan: ImportPlanInfo) -> list[OrganizeRefusal]:
    """Folders of the library found inside the source: they are left out, not looked into."""
    return [r for r in plan.refused if r.code == NOT_WALKED]


def refusals(plan: ImportPlanInfo) -> list[OrganizeRefusal]:
    """Everything else that will not be imported, and why."""
    return [r for r in plan.refused if r.code != NOT_WALKED]


def file_json(file: ImportFile) -> dict[str, Any]:
    return {
        "source": show(file.source),
        "destination": show(file.destination),
        "date": date_text(file),
        "date_only": file.date_only,
        "date_source": file.date_source,
        "date_conflict": file.date_conflict,
        "changes": list(file.changes),
    }


def known_json(known: ImportKnown) -> dict[str, Any]:
    return {
        "source": show(known.source),
        "code": known.code,
        "match": show(known.match),
        "id": known.file_id,
    }


def refusal_json(refusal: OrganizeRefusal) -> dict[str, Any]:
    return {"path": show(refusal.path), "code": refusal.code, "message": refusal.message}


def summary_json(plan: ImportPlanInfo, size: int) -> dict[str, int]:
    known = [k for k in plan.known if k.code == "in_library"]
    return {
        "new_files": len(plan.files),
        "new_bytes": size,
        "known": len(known),
        "duplicates_in_source": len(plan.known) - len(known),
        "folders_not_walked": len(not_walked(plan)),
        "refused": len(refusals(plan)),
    }


def plan_json(plan: ImportPlanInfo, size: int) -> dict[str, Any]:
    return {
        "source": show(plan.source),
        "target": show(plan.target),
        "template": plan.template,
        "summary": summary_json(plan, size),
        "files": [file_json(file) for file in plan.files],
        "known": [known_json(k) for k in plan.known if k.code == "in_library"],
        "duplicates_in_source": [known_json(k) for k in plan.known if k.code != "in_library"],
        "not_walked": [refusal_json(r) for r in not_walked(plan)],
        "refused": [refusal_json(r) for r in refusals(plan)],
    }


def print_file(file: ImportFile) -> None:
    """One copy, then what is worth a second look: a date the name contradicts, a new name."""
    out(f"  {show(file.source)} -> {show(file.destination)}")
    out(f"      date {date_text(file)} (from {file.date_source})")
    if file.date_conflict:
        out(f"      CONFLICT: {file.date_conflict}")
    for change in file.changes:
        out(f"      NAME CHANGED: {change}")


def print_known(title: str, known: list[ImportKnown]) -> None:
    if not known:
        return
    out(title)
    for item in known[:SHOWN_FILES]:
        out(f"  {show(item.source)}: {_KNOWN_WORDS.get(item.code, item.code)} {show(item.match)}")
    if len(known) > SHOWN_FILES:
        out(f"  ... and {len(known) - SHOWN_FILES} more (use --json for all)")


def print_refusals(title: str, refused: list[OrganizeRefusal]) -> None:
    if not refused:
        return
    out(title)
    for refusal in refused[:SHOWN_FILES]:
        out(f"  {show(refusal.path)}: {refusal.message} ({refusal.code})")
    if len(refused) > SHOWN_FILES:
        out(f"  ... and {len(refused) - SHOWN_FILES} more")


def print_plan(plan: ImportPlanInfo, size: int) -> None:
    out(f"Source: {show(plan.source)}")
    out(f"Target: {show(plan.target)}")
    out(f"Template: {plan.template}")
    for file in plan.files[:SHOWN_FILES]:
        print_file(file)
    if len(plan.files) > SHOWN_FILES:
        out(f"  ... and {len(plan.files) - SHOWN_FILES} more (use --json for all)")
    in_library = [k for k in plan.known if k.code == "in_library"]
    in_source = [k for k in plan.known if k.code != "in_library"]
    print_known(
        f"{counted(len(in_library), 'file')} {either(len(in_library), 'is', 'are')} "
        "in the library already (not copied):",
        in_library,
    )
    print_known(
        f"{counted(len(in_source), 'file')} {either(len(in_source), 'repeats', 'repeat')} "
        "another file of the source:",
        in_source,
    )
    print_refusals(
        f"{counted(len(not_walked(plan)), 'folder')} "
        f"{either(len(not_walked(plan)), 'was', 'were')} not looked into:",
        not_walked(plan),
    )
    print_refusals(f"{counted(len(refusals(plan)), 'file')} will not be copied:", refusals(plan))
    out(
        f"{counted(len(plan.files), 'new file')}, {human_size(size)} in all; "
        f"{len(plan.known)} known, {len(refusals(plan))} refused."
    )


def print_outcome(info: ImportInfo) -> None:
    out(
        f"Copied {info.count(DONE)} of {counted(len(info.results), 'file')} "
        f"(session {info.session_id})."
    )
    if info.stopped:
        say(f"The import stopped: {info.stopped}")
    if info.not_reached:
        say(
            f"{counted(info.not_reached, 'file')} {either(info.not_reached, 'was', 'were')} "
            "not reached. Run the same command again to go on."
        )
    print_problems(info.results, info.problems)
    if info.count(DONE):
        say("Run `mediasift undo` to take the copies back (the source is never changed).")


def finished_early(info: ImportInfo) -> bool:
    """True when something was left undone: a file not copied, a stop, files not reached."""
    return info.count(DONE) < len(info.results) or bool(info.stopped) or info.not_reached > 0


@click.command("import", cls=Leaf)
@click.argument("source", type=click.Path(file_okay=False, path_type=Path))
@click.argument("target", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--template",
    default=ORGANIZE_TEMPLATE,
    show_default=True,
    help="Where a file goes below TARGET, e.g. {year}/{month:02}/{name}{ext}.",
)
@click.option(
    "--type",
    "media_types",
    type=click.Choice(MEDIA_TYPES),
    multiple=True,
    help="Only this kind of media (repeat for several).",
)
@click.option("--yes", is_flag=True, help="Copy the files. Without it nothing changes.")
def import_command(
    source: Path, target: Path, template: str, media_types: tuple[str, ...], yes: bool
) -> None:
    """Show which files of SOURCE are new (a dry run), or with --yes, copy them.

    SOURCE is a folder outside your library: a memory card, a phone mounted as a drive, any
    folder. TARGET is a folder inside one of your folders; it need not exist yet. Files whose
    content the library has already, or that repeat another file of the source, are skipped.
    The rest are copied to TARGET/<template>, named from the date they were taken. Every copy
    is checked, nothing is overwritten, and the source is never changed or deleted. Run it
    again after an interruption to go on; undo with ``mediasift undo``.
    """
    chosen_types = list(media_types) or None
    applied: ImportInfo | None = None
    try:
        with open_library() as library, job_context() as job:
            if yes:
                plan, applied = library.import_files(source, target, template, chosen_types, job)
            else:
                plan = library.import_plan(source, target, template, chosen_types, job)
    except JobCancelled:
        if env_of().json:
            emit_json("import", {"cancelled": True})
        say("Cancelled. What was copied is logged; run `mediasift undo` to take it back.")
        finish(int(ExitCode.CANCELLED))
        return
    size = total_size(plan)
    if env_of().json:
        payload: dict[str, Any] = {"dry_run": not yes, "plan": plan_json(plan, size)}
        if applied is not None:
            payload["session"] = applied.session_id
            payload["state"] = applied.state
            payload["stopped"] = applied.stopped
            payload["not_reached"] = applied.not_reached
            payload["results"] = [result_json(r) for r in applied.results]
            payload["problems"] = list(applied.problems)
        emit_json("import", payload)
    elif applied is None:
        print_plan(plan, size)
        if plan.files:
            say("Nothing was changed. Run again with --yes to copy the files.")
    else:
        print_outcome(applied)
    if applied is not None and finished_early(applied):
        finish(int(ExitCode.PARTIAL))
