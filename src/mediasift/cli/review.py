"""``mediasift similar``, ``mediasift bursts`` and ``mediasift review``."""

from __future__ import annotations

from typing import Any

import click

from mediasift.api import (
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    BurstSummary,
    ExitCode,
    GroupInfo,
    JobCancelled,
    Library,
    MemberInfo,
    SimilarSummary,
    SuggestInfo,
    bitrate_text,
    clock_text,
    human_size,
    range_text,
)
from mediasift.cli.common import Leaf, emit_json, env_of, finish, iso, open_library, out, say, show
from mediasift.cli.progress import job_context

DEFAULT_LIMIT = 20
PAGE = 200

# What people type, and the kind of group it means.
KIND_NAMES = {
    "exact": "exact",
    "similar": "similar_image",
    "burst": "burst",
    "bursts": "burst",
    "similar_video": SIMILAR_VIDEO,
    "videos": SIMILAR_VIDEO,
    "video_clip": VIDEO_CLIP,
    "clips": VIDEO_CLIP,
}
VIDEO_KINDS = frozenset({SIMILAR_VIDEO, VIDEO_CLIP})
MARKS = {"keep": "KEEP  ", "remove": "remove", "undecided": "?     ", None: "      "}


kind_option = click.option(
    "--kind",
    type=click.Choice(sorted(KIND_NAMES)),
    default="exact",
    show_default=True,
    help="Which groups: identical files, similar pictures, bursts, video copies (similar_video) "
    "or clips (video_clip).",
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
    """A group as JSON. Video groups add what tells their members apart (see ``video_json``)."""
    video = group.kind in VIDEO_KINDS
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
                **(video_json(m) if video else {}),
            }
            for m in group.members
        ],
    }


def video_json(member: MemberInfo) -> dict[str, Any]:
    """A video member's role and facts; seconds and bits a second, None when unknown."""
    return {
        "centre": member.centre,
        "by_sound": member.by_sound,
        "clip_range": None if member.clip_range is None else list(member.clip_range),
        "duration": member.duration,
        "width": member.width,
        "height": member.height,
        "fps": member.fps,
        "video_codec": member.video_codec,
        "bitrate": member.bitrate,
        "match": member.match_note,
    }


def video_marks(kind: str, member: MemberInfo) -> str:
    """Length, size, and the member's part in a video group, in brackets; empty otherwise."""
    if kind not in VIDEO_KINDS:
        return ""
    marks = []
    if member.duration is not None:
        marks.append(clock_text(member.duration))
    if member.width and member.height:
        marks.append(f"{member.width}×{member.height}")
    if member.centre and kind == VIDEO_CLIP:
        marks.append("full video")
    if member.clip_range is not None:
        marks.append(f"clip {range_text(*member.clip_range)}")
    if member.by_sound:
        marks.append("sound only")
    return f"  [{', '.join(marks)}]" if marks else ""


def explain(member: MemberInfo) -> str:
    """How a member matched and what is known of its quality, for ``review --explain``."""
    facts = [member.match_note] if member.match_note else []
    if member.width and member.height:
        facts.append(f"{member.width}×{member.height}")
    if member.fps:
        facts.append(f"{member.fps:g} fps")
    if member.video_codec:
        facts.append(member.video_codec)
    if member.bitrate:
        facts.append(bitrate_text(member.bitrate))
    return "; ".join(facts)


def print_group(number: int, group: GroupInfo, *, explained: bool = False) -> None:
    out(
        f"Group {number} (#{group.id}): {len(group.members)} files, "
        f"{human_size(group.reclaimable_bytes)} can be freed"
    )
    for m in group.members:
        mark = MARKS.get(m.decision, "      ")
        who = " (you)" if m.decided_by == "user" else ""
        why = f"  {m.reason}{who}" if m.reason or who else ""
        marks = video_marks(group.kind, m)
        out(f"  {mark} [{m.file_id}] {show(m.path)}  {human_size(m.size)}{marks}{why}")
        if explained and (facts := explain(m)):
            out(f"           {facts}")


def list_groups(
    command: str,
    kind: str,
    limit: int,
    show_all: bool,
    extra: dict[str, Any],
    *,
    explained: bool = False,
) -> None:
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
        print_group(number, group, explained=explained)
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
    list_groups("similar", "similar_image", limit, show_all, {"similar": fields_of(found)})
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
    list_groups("bursts", "burst", limit, show_all, {"bursts": fields_of(found)})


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
@click.option(
    "--explain",
    "explained",
    is_flag=True,
    help="Under each file, how it matched and what is known of its quality.",
)
def review(
    kind: str,
    auto: bool,
    settings: tuple[tuple[str, str, str], ...],
    forget: tuple[int, ...],
    limit: int,
    show_all: bool,
    explained: bool,
) -> None:
    """Show groups with what would be kept and removed, why, and change the decisions.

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
    extra = {"kind": chosen, "suggested": None if suggested is None else fields_of(suggested)}
    list_groups("review", chosen, limit, show_all, extra, explained=explained)


def _number(text: str) -> int:
    try:
        return int(text.lstrip("#"))
    except ValueError:
        raise click.BadParameter(f"{text!r} is not a number") from None


def fields_of(value: object) -> dict[str, Any]:
    """A result's fields by name, for JSON."""
    slots = getattr(type(value), "__slots__", ())
    return {name: getattr(value, name) for name in slots}
