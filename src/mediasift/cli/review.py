"""``mediasift similar``, ``mediasift bursts`` and ``mediasift review``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import click

from mediasift.api import (
    AUDIO_KINDS,
    AUDIO_TAGS,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    VOICE_NOTE,
    BurstSummary,
    ExitCode,
    FileExplanation,
    GroupInfo,
    JobCancelled,
    Library,
    MemberInfo,
    RuleEffect,
    SimilarSummary,
    SuggestInfo,
    bitrate_text,
    clock_text,
    codec_text,
    human_size,
    range_text,
)
from mediasift.cli.common import Leaf, emit_json, env_of, finish, iso, open_library, out, say, show
from mediasift.cli.progress import job_context
from mediasift.cli.wording import counted, either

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
    "audio": SIMILAR_AUDIO,
    "similar_audio": SIMILAR_AUDIO,
    "voice": VOICE_NOTE,
    "voice_note": VOICE_NOTE,
    "tags": AUDIO_TAGS,
    "audio_tags": AUDIO_TAGS,
}
VIDEO_KINDS = frozenset({SIMILAR_VIDEO, VIDEO_CLIP})
TAG_HINT = "maybe the same song, by its tags only"
RULES_CHANGED = (
    "The rules, the files or your decisions changed since this was suggested: --auto suggests anew."
)
NOTHING_LEFT = (
    "Nothing left here: the files of the groups that were found were moved or changed, or are "
    "gone. After new files were added, scan and search again: there may be more."
)
MARKS = {"keep": "KEEP  ", "remove": "remove", "undecided": "?     ", None: "      "}

kind_option = click.option(
    "--kind",
    type=click.Choice(sorted(KIND_NAMES)),
    default="exact",
    show_default=True,
    help="Which groups: identical files, similar pictures, bursts, video copies (similar_video), "
    "clips (video_clip), copies of a recording (audio), of voice notes (voice), or files that "
    "only have the same artist and title (tags).",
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


Explained = Mapping[int, FileExplanation]
"""What ``review --explain`` knows of the files of a group, by file id."""


def group_json(number: int, group: GroupInfo, why: Explained | None = None) -> dict[str, Any]:
    """A group as JSON. Video and sound groups add what tells their members apart, and ``why``
    what the rules say about each file."""
    extra = {**dict.fromkeys(VIDEO_KINDS, video_json), **dict.fromkeys(AUDIO_KINDS, audio_json)}
    facts = extra.get(group.kind)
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
                **(facts(m) if facts else {}),
                **({"rules": rules_json(why[m.file_id])} if why and m.file_id in why else {}),
            }
            for m in group.members
        ],
    }


def rules_json(found: FileExplanation) -> dict[str, Any]:
    return {
        "keeper": found.keeper,
        "compared_with": found.compared_with,
        "outdated": found.outdated,
        "apart": [fields_of(rule) for rule in found.rules],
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


def audio_json(member: MemberInfo) -> dict[str, Any]:
    """A sound file's part in its group, its tags as written and its format; None if unknown."""
    return {
        "centre": member.centre,
        "duration": member.duration,
        "artist": member.artist,
        "album": member.album,
        "title": member.title,
        "track": member.track,
        "audio_codec": member.audio_codec,
        "bitrate": member.bitrate,
        "sample_rate": member.sample_rate,
        "channels": member.channels,
        "lossless": member.lossless,
        "has_cover": member.has_cover,
        "match": member.match_note,
    }


def audio_marks(member: MemberInfo) -> str:
    """Length, codec and bit rate of a sound file, in brackets."""
    marks = []
    if member.duration is not None:
        marks.append(clock_text(member.duration))
    if member.audio_codec:
        marks.append(codec_text(member.audio_codec))
    if member.bitrate:
        marks.append(bitrate_text(member.bitrate))
    return f"  [{', '.join(marks)}]" if marks else ""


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
    if member.audio_codec:
        facts.append(codec_text(member.audio_codec) + (", lossless" if member.lossless else ""))
    if member.bitrate:
        facts.append(bitrate_text(member.bitrate))
    if member.sample_rate:
        facts.append(f"{member.sample_rate / 1000:g} kHz")
    tags = " - ".join(tag for tag in (member.artist, member.album, member.title) if tag)
    if tags:
        facts.append(f"tags: {tags}")
    if member.has_cover:
        facts.append("has a cover")
    return "; ".join(facts)


def rule_lines(found: FileExplanation) -> list[str]:
    """Every rule that tells a file from the kept one, and the kept one from the best of the
    others: what decided, what agrees with it, and what speaks for the other file."""
    if found.compared_with is None:
        return []
    this, other = "this file", f"[{found.compared_with}]"
    kept, given_up = (this, other) if found.keeper else (other, this)
    for_kept = [rule for rule in found.rules if rule.ahead is found.keeper]
    decided = said(rule for rule in for_kept if rule.decided)
    also = said((rule for rule in for_kept if not rule.decided), decided)
    against = said(rule for rule in found.rules if rule.ahead is not found.keeper)
    lines = []
    if decided:
        lines.append(f"{kept} is ranked above {given_up} by: {decided}")
    if also:
        lines.append(f"{'also for' if decided else 'for'} {kept}: {also}")
    if against:
        lines.append(f"for {given_up}: {against}")
    return lines or [f"no rule tells {this} from {other}"]


def said(rules: Iterable[RuleEffect], before: str = "") -> str:
    """The reasons of rules, each once: two rules may say the same, or one what several do."""
    told: list[str] = []
    for rule in rules:
        reason = rule.reason or rule.title
        if f", {reason}, " not in f", {', '.join([before, *told])}, ":
            told.append(reason)
    return ", ".join(told)


def print_group(number: int, group: GroupInfo, explained: Explained | None = None) -> None:
    freed = f"{human_size(group.reclaimable_bytes)} can be freed"
    out(
        f"Group {number} (#{group.id}): {counted(len(group.members), 'file')}, "
        f"{TAG_HINT if group.kind == AUDIO_TAGS else freed}"
    )
    for m in group.members:
        mark = MARKS.get(m.decision, "      ")
        who = " (you)" if m.decided_by == "user" else ""
        why = f"  {m.reason}{who}" if m.reason or who else ""
        marks = audio_marks(m) if group.kind in AUDIO_KINDS else video_marks(group.kind, m)
        out(f"  {mark} [{m.file_id}] {show(m.path)}  {human_size(m.size)}{marks}{why}")
        if explained is None:
            continue
        if facts := explain(m):
            out(f"           {facts}")
        for line in rule_lines(explained[m.file_id]) if m.file_id in explained else ():
            out(f"           {line}")
    if explained and any(found.outdated for found in explained.values()):
        out(f"  {RULES_CHANGED}")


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
        nothing_left = not groups and library.count_groups(kind).gone > 0
        why: dict[int, Explained] = {}
        if explained:
            why = {g.id: {f.file_id: f for f in library.explain_group(g.id)} for g in groups}
    if env_of().json:
        payload = {
            **extra,
            "shown": len(groups),
            "more": more,
            "groups": [group_json(n, g, why.get(g.id)) for n, g in enumerate(groups, start=1)],
        }
        emit_json(command, payload)
        return
    if nothing_left:
        say(NOTHING_LEFT)
    for number, group in enumerate(groups, start=1):
        print_group(number, group, why.get(group.id))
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
            f"{counted(found.groups, 'group')} of similar pictures among "
            f"{counted(found.images, 'picture')}; "
            f"{human_size(found.reclaimable_bytes)} could be freed."
        )
        if found.low_detail:
            pictures = either(found.low_detail, "picture", "pictures")
            say(
                f"{found.low_detail} plain {pictures} (almost one colour) "
                f"{either(found.low_detail, 'is', 'are')} only matched exactly."
            )
        if found.unavailable:
            need = either(found.unavailable, "needs", "need")
            say(
                f"{counted(found.unavailable, 'picture')} {need} an optional reader "
                "(HEIC or RAW support)."
            )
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
            f"{counted(found.groups, 'burst')} among "
            f"{counted(found.dated, 'picture')} with a time taken "
            f"({counted(found.shots, 'shot')} in bursts)."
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
    help="Under each file, how it matched, what is known of its quality, and every rule that "
    "tells it from the kept file.",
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
    if suggested is not None and chosen == AUDIO_TAGS and not env_of().json:
        out(
            f"{counted(suggested.groups, 'group')} of files that only their tags connect: "
            f"nothing is suggested for {either(suggested.groups, 'it', 'them')}, "
            "listen and decide yourself (--set)."
        )
    elif suggested is not None and not env_of().json:
        out(
            f"Suggested a keeper in {counted(suggested.groups, 'group')}: "
            f"{suggested.keep} to keep, "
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
