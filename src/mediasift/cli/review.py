"""``mediasift similar``, ``mediasift bursts`` and ``mediasift review``."""

from __future__ import annotations

from typing import Any

import click

from mediasift.api import (
    BurstSummary,
    ExitCode,
    GroupInfo,
    JobCancelled,
    Library,
    SimilarSummary,
    SuggestInfo,
    human_size,
)
from mediasift.cli.common import Leaf, emit_json, env_of, finish, iso, open_library, out, say, show
from mediasift.cli.progress import job_context

DEFAULT_LIMIT = 20
PAGE = 200

# What people type, and the kind of group it means.
KIND_NAMES = {"exact": "exact", "similar": "similar_image", "burst": "burst", "bursts": "burst"}
MARKS = {"keep": "KEEP  ", "remove": "remove", "undecided": "?     ", None: "      "}


kind_option = click.option(
    "--kind",
    type=click.Choice(sorted(KIND_NAMES)),
    default="exact",
    show_default=True,
    help="Which groups: identical files, similar pictures or bursts.",
)


def first_groups(library: Library, kind: str, limit: int | None) -> tuple[list[GroupInfo], bool]:
    """The first ``limit`` groups of a kind, and whether more follow."""
    picked: list[GroupInfo] = []
    after = None
    while True:
        page = library.list_groups(kind, limit=PAGE, after=after)
        for group in page.groups:
            if limit is not None and len(picked) == limit:
                return picked, True
            picked.append(group)
        if page.next is None:
            return picked, False
        after = page.next


def group_json(number: int, group: GroupInfo) -> dict[str, Any]:
    return {
        "number": number,
        "id": group.id,
        "kind": group.kind,
        "reclaimable_bytes": group.reclaimable_bytes,
        "files": [
            {
                "id": m.file_id,
                "path": show(m.path),
                "size": m.size,
                "modified": iso(m.mtime),
                "media_type": m.media_type,
                "hardlink_of": m.hardlink_of,
                "decision": m.decision,
                "decided_by": m.decided_by,
                "reason": m.reason,
            }
            for m in group.members
        ],
    }


def print_group(number: int, group: GroupInfo) -> None:
    out(
        f"Group {number} (#{group.id}): {len(group.members)} files, "
        f"{human_size(group.reclaimable_bytes)} can be freed"
    )
    for m in group.members:
        mark = MARKS.get(m.decision, "      ")
        who = " (you)" if m.decided_by == "user" else ""
        why = f"  {m.reason}{who}" if m.reason or who else ""
        out(f"  {mark} [{m.file_id}] {show(m.path)}  {human_size(m.size)}{why}")


def list_groups(command: str, kind: str, limit: int, show_all: bool, extra: dict[str, Any]) -> None:
    with open_library(write=False) as library:
        groups, more = first_groups(library, kind, None if show_all else limit)
    if env_of().json:
        payload = {
            **extra,
            "shown": len(groups),
            "more": more,
            "groups": [group_json(n, g) for n, g in enumerate(groups, start=1)],
        }
        emit_json(command, payload)
        return
    for number, group in enumerate(groups, start=1):
        print_group(number, group)
    if more:
        say(f"More groups exist; use --all to list them (showing {len(groups)}).")


def cancelled(command: str) -> None:
    if env_of().json:
        emit_json(command, {"cancelled": True})
    say("Cancelled. The work done so far is kept; run again to continue.")
    finish(int(ExitCode.CANCELLED))


def parse_threshold(ctx: click.Context, param: click.Parameter, value: str) -> int | str:
    if value in ("strict", "normal", "loose"):
        return value
    try:
        number = int(value)
    except ValueError:
        raise click.BadParameter("give strict, normal, loose or a number of bits") from None
    if not 0 <= number <= 32:
        raise click.BadParameter("a number of bits from 0 to 32")
    return number


@click.command(cls=Leaf)
@click.option(
    "--threshold",
    default="normal",
    show_default=True,
    callback=parse_threshold,
    help="How alike pictures must be: strict, normal, loose, or 0 to 32 bits.",
)
@click.option("--limit", type=click.IntRange(min=1), default=DEFAULT_LIMIT, show_default=True)
@click.option("--all", "show_all", is_flag=True, help="List every group.")
def similar(threshold: int | str, limit: int, show_all: bool) -> None:
    """Find pictures that look alike: resized, recompressed, edited or screenshot copies.

    Nothing is changed on disk. Run ``mediasift review --kind similar --auto`` to get a
    suggested keeper in every group.
    """
    try:
        with open_library() as library, job_context() as job:
            found: SimilarSummary = library.find_similar(threshold, job)
    except JobCancelled:
        cancelled("similar")
        return
    if not env_of().json:
        out(
            f"{found.groups} groups of similar pictures among {found.images} pictures; "
            f"{human_size(found.reclaimable_bytes)} could be freed."
        )
        if found.low_detail:
            say(f"{found.low_detail} plain pictures (almost one colour) are only matched exactly.")
        if found.unavailable:
            say(f"{found.unavailable} pictures need an optional reader (HEIC or RAW support).")
    list_groups("similar", "similar_image", limit, show_all, {"similar": _fields(found)})
    finish(int(ExitCode.PARTIAL) if found.unreadable else 0)


@click.command(cls=Leaf)
@click.option("--limit", type=click.IntRange(min=1), default=DEFAULT_LIMIT, show_default=True)
@click.option("--all", "show_all", is_flag=True, help="List every group.")
def bursts(limit: int, show_all: bool) -> None:
    """Find bursts: shots taken seconds apart by one camera, to pick the best of.

    Nothing in a burst is ever marked for removal by itself; you choose.
    """
    try:
        with open_library() as library, job_context() as job:
            found: BurstSummary = library.find_bursts(job)
    except JobCancelled:
        cancelled("bursts")
        return
    if not env_of().json:
        out(
            f"{found.groups} bursts among {found.dated} pictures with a time taken "
            f"({found.shots} shots in bursts)."
        )
    list_groups("bursts", "burst", limit, show_all, {"bursts": _fields(found)})


@click.command(cls=Leaf)
@kind_option
@click.option("--auto", is_flag=True, help="Suggest a file to keep in every group first.")
@click.option(
    "--set",
    "settings",
    nargs=3,
    multiple=True,
    metavar="GROUP FILE CHOICE",
    help="Decide yourself: group #id, file [id], keep / remove / undecided (as listed).",
)
@click.option(
    "--forget", "forget", multiple=True, type=int, metavar="GROUP", help="Forget your decisions."
)
@click.option("--limit", type=click.IntRange(min=1), default=DEFAULT_LIMIT, show_default=True)
@click.option("--all", "show_all", is_flag=True, help="List every group.")
def review(
    kind: str,
    auto: bool,
    settings: tuple[tuple[str, str, str], ...],
    forget: tuple[int, ...],
    limit: int,
    show_all: bool,
) -> None:
    """Show groups with what would be kept and removed, and change the decisions.

    Your own decisions always win over suggestions. Nothing is changed on disk: run
    ``mediasift apply`` to see the plan, and ``mediasift apply --yes`` to carry it out.
    """
    chosen = KIND_NAMES[kind]
    suggested: SuggestInfo | None = None
    if auto or settings or forget:
        try:
            with open_library() as library:
                for group_id in forget:
                    library.forget_decisions(group_id)
                if auto:
                    with job_context() as job:
                        suggested = library.suggest(chosen, job)
                for group, file, choice in settings:
                    library.decide(_number(group), _number(file), choice.lower())
        except JobCancelled:
            cancelled("review")
            return
    if suggested is not None and not env_of().json:
        out(
            f"Suggested a keeper in {suggested.groups} groups: {suggested.keep} to keep, "
            f"{suggested.remove} to remove, {suggested.undecided} for you to decide."
        )
    extra = {"kind": chosen, "suggested": None if suggested is None else _fields(suggested)}
    list_groups("review", chosen, limit, show_all, extra)


def _number(text: str) -> int:
    try:
        return int(text.lstrip("#"))
    except ValueError:
        raise click.BadParameter(f"{text!r} is not a number") from None


def _fields(value: object) -> dict[str, Any]:
    slots = getattr(type(value), "__slots__", ())
    return {name: getattr(value, name) for name in slots}
