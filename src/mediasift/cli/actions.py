"""``mediasift apply``, ``mediasift undo`` and ``mediasift history``."""

from __future__ import annotations

from typing import Any

import click

from mediasift.api import (
    ATTENTION,
    DONE,
    ActionResult,
    ApplyInfo,
    ExitCode,
    JobCancelled,
    PlanInfo,
    UndoInfo,
    human_size,
)
from mediasift.cli.common import Leaf, emit_json, env_of, finish, open_library, out, say, show
from mediasift.cli.progress import job_context
from mediasift.cli.review import KIND_NAMES, kind_option
from mediasift.cli.wording import counted, either

SHOWN_FILES = 50
_KIND_WORDS = {"retag": "tag fix"}
"""Kinds of session whose stored name says little to people."""


def plan_json(plan: PlanInfo) -> dict[str, Any]:
    return {
        "kind": plan.kind,
        "to": plan.backend,
        "groups": plan.groups,
        "bytes_freed": plan.bytes_freed,
        "files": [
            {
                "id": f.file_id,
                "group": f.group_id,
                "path": show(f.path),
                "destination": show(f.destination),
                "frees": f.frees,
                "kept": [show(path) for path in f.keepers],
                "goes_with": None if f.goes_with is None else show(f.goes_with),
                "reason": f.reason,
            }
            for f in plan.files
        ],
        "warnings": list(plan.warnings),
        "refused_groups": list(plan.refused_groups),
    }


def result_json(result: ActionResult) -> dict[str, Any]:
    return {
        "id": result.file_id,
        "path": show(result.path),
        "state": result.state,
        "code": result.code,
        "message": result.message,
        "stored": None if result.stored is None else show(result.stored),
    }


def print_plan(plan: PlanInfo) -> None:
    where = "the quarantine folder" if plan.backend == "quarantine" else "the Recycle Bin / Trash"
    out(
        f"{counted(len(plan.files), 'file')} in {counted(plan.groups, 'group')} "
        f"would move to {where}, "
        f"freeing {human_size(plan.bytes_freed)}."
    )
    for f in plan.files[:SHOWN_FILES]:
        if f.goes_with is not None:
            # Nobody decided this one: say whose part it is, so it is no surprise.
            out(f"  remove {show(f.path)}  (goes with {show(f.goes_with)})")
            continue
        kept = show(f.keepers[0]) if f.keepers else "?"
        out(f"  remove {show(f.path)}  (keeping {kept})")
    if len(plan.files) > SHOWN_FILES:
        out(f"  ... and {len(plan.files) - SHOWN_FILES} more (use --json for all)")
    for warning in plan.warnings:
        say(f"note: {warning}")


def print_problems(results: tuple[ActionResult, ...], problems: tuple[str, ...]) -> None:
    for result in results:
        if result.state != DONE:
            why = result.code or result.state
            say(f"  {result.state}: {show(result.path)} ({why}) {result.message}".rstrip())
    for problem in problems:
        say(f"problem: {problem}")


@click.command(cls=Leaf)
@kind_option
@click.option(
    "--to",
    "backend",
    type=click.Choice(["quarantine", "trash"]),
    default=None,
    help="Where removed files go (default: the setting, quarantine unless changed).",
)
@click.option("--group", "groups", type=int, multiple=True, metavar="ID", help="Only these.")
@click.option("--yes", is_flag=True, help="Carry the plan out. Without it nothing changes.")
def apply(kind: str, backend: str | None, groups: tuple[int, ...], yes: bool) -> None:
    """Show what would be removed (a dry run), or with --yes, do it.

    Files decided "remove" move to a quarantine folder inside their own folder, or to the
    Recycle Bin / Trash; nothing is ever deleted. Each file is checked again right before
    it moves, and one that changed since the scan is left alone. Undo with ``mediasift undo``.
    """
    chosen = KIND_NAMES[kind]
    group_ids = list(groups) or None
    try:
        with open_library() as library, job_context() as job:
            if not yes:
                plan = library.plan(chosen, group_ids, backend, job)
                applied: ApplyInfo | None = None
            else:
                plan, applied = library.apply(chosen, group_ids, backend, job)
    except JobCancelled:
        if env_of().json:
            emit_json("apply", {"cancelled": True})
        say("Cancelled. What was moved is logged; run `mediasift undo` to bring it back.")
        finish(int(ExitCode.CANCELLED))
        return
    if env_of().json:
        payload: dict[str, Any] = {"dry_run": not yes, "plan": plan_json(plan)}
        if applied is not None:
            payload["session"] = applied.session_id
            payload["state"] = applied.state
            payload["bytes_freed"] = applied.bytes_freed
            payload["results"] = [result_json(r) for r in applied.results]
            payload["problems"] = list(applied.problems)
        emit_json("apply", payload)
    elif applied is None:
        print_plan(plan)
        if plan.files:
            say("Nothing was changed. Run again with --yes to carry this out.")
    else:
        out(
            f"Moved {applied.count(DONE)} of {counted(len(applied.results), 'file')}, "
            f"freeing {human_size(applied.bytes_freed)} (session {applied.session_id})."
        )
        print_problems(applied.results, applied.problems)
        if applied.count(DONE):
            say("Run `mediasift undo` to bring them back.")
    if applied is not None and applied.count(DONE) < len(applied.results):
        finish(int(ExitCode.PARTIAL))


@click.command(cls=Leaf)
@click.argument("session", type=int, required=False)
def undo(session: int | None) -> None:
    """Undo one session, the latest by default: files go back to how and where they were.

    Removed and moved files return to their folders, imported copies are taken back, and files
    whose tags were fixed are replaced by their originals. Nothing is overwritten: a file
    whose place is taken comes back beside it, named "name (restored 1)". Running undo again
    continues with what is left.
    """
    with open_library() as library, job_context() as job:
        done: UndoInfo = library.undo(session, job)
    if env_of().json:
        emit_json(
            "undo",
            {
                "session": done.session_id,
                "undone_session": done.undone_session,
                "undone_kind": done.undone_kind,
                "state": done.state,
                "results": [result_json(r) for r in done.results],
                "renamed": [show(path) for path in done.renamed],
                "problems": list(done.problems),
            },
        )
    else:
        share = f"{done.count(DONE)} of {counted(len(done.results), 'file')}"
        if done.undone_kind == "retag":
            out(f"Put the old tags back in {share} of session {done.undone_session}.")
        else:
            out(f"Restored {share} of session {done.undone_session}.")
        for path in done.renamed:
            say(f"  restored beside the file now at its place: {show(path)}")
        print_problems(done.results, done.problems)
    if done.count(DONE) < len(done.results):
        attention = done.count(ATTENTION)
        if attention and not env_of().json:
            say(
                f"{counted(attention, 'file')} {either(attention, 'needs', 'need')} your "
                f"attention; nothing was changed for {either(attention, 'it', 'them')}."
            )
        finish(int(ExitCode.PARTIAL))


@click.command(cls=Leaf)
@click.option("--limit", type=click.IntRange(min=1), default=20, show_default=True)
def history(limit: int) -> None:
    """List what was done, newest first: files removed, organized, imported, tags fixed, undone."""
    with open_library(write=False) as library:
        sessions = library.history(limit)
    if env_of().json:
        emit_json(
            "history",
            {
                "sessions": [
                    {
                        "id": s.id,
                        "kind": s.kind,
                        "state": s.state,
                        "started": s.created_at,
                        "finished": s.finished_at,
                        "summary": dict(s.summary),
                    }
                    for s in sessions
                ]
            },
        )
        return
    if not sessions:
        out("Nothing has been done yet.")
    for s in sessions:
        counts = s.summary.get("counts", {})
        moved = counts.get(DONE, 0) if isinstance(counts, dict) else 0
        kind = "music" if s.summary.get("music") is True else _KIND_WORDS.get(s.kind, s.kind)
        out(f"  {s.id:>4}  {kind:<8}  {s.state:<16}  {s.created_at}  {counted(moved, 'file')}")
