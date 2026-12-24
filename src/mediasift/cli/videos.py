"""``mediasift videos`` and ``mediasift clips``."""

from __future__ import annotations

from pathlib import Path

import click

from mediasift.api import (
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    ClipSummary,
    ExitCode,
    JobCancelled,
    VideoSummary,
    human_size,
)
from mediasift.cli.common import Leaf, env_of, finish, open_library, out, say, show
from mediasift.cli.progress import job_context
from mediasift.cli.review import (
    DEFAULT_LIMIT,
    cancelled,
    fields_of,
    list_groups,
    parse_threshold,
)
from mediasift.cli.wording import counted, either


def tools_missing(reason: str, unread: int, config: Path, *, what: str = "video") -> None:
    """The line people need when ffmpeg cannot be used: what to do, and where to set it."""
    said = f"{what.capitalize()}s cannot be read now"
    if unread:
        said = f"{counted(unread, what)} {either(unread, 'was', 'were')} not read"
    say(f"{said}: {reason}.")
    say(f"Install ffmpeg, or set [tools] ffmpeg and ffprobe in {show(config)}.")


@click.command(cls=Leaf)
@click.option(
    "--threshold",
    default="normal",
    show_default=True,
    callback=parse_threshold,
    help="How alike the pictures must be: strict, normal, loose, or 0 to 32 bits.",
)
@click.option("--limit", type=click.IntRange(min=1), default=DEFAULT_LIMIT, show_default=True)
@click.option("--all", "show_all", is_flag=True, help="List every group.")
def videos(threshold: int | str, limit: int, show_all: bool) -> None:
    """Find copies of whole videos: re-encoded, scaled, re-muxed, at another frame rate.

    A copy marked "sound only" has the same sound over its whole length but a different
    picture (mirrored, filtered, or another video under the same song): it is never marked
    for removal by itself. Needs ffmpeg. Nothing is changed on disk. Run ``mediasift review
    --kind similar_video --auto`` to get a suggested keeper in every group.
    """
    try:
        with open_library() as library, job_context() as job:
            found: VideoSummary = library.find_videos(threshold, job)
            config = library.directory / "config.toml"
    except JobCancelled:
        cancelled("videos")
        return
    if not env_of().json:
        if found.unavailable_reason is not None:
            tools_missing(found.unavailable_reason, found.unavailable, config)
        out(
            f"{counted(found.groups, 'group')} of copies among "
            f"{counted(found.videos, 'video')}; "
            f"{human_size(found.reclaimable_bytes)} could be freed."
        )
        if found.low_detail:
            were = either(
                found.low_detail,
                "is mostly black or flat and was",
                "are mostly black or flat and were",
            )
            say(f"{counted(found.low_detail, 'video')} that {were} left out.")
        if found.sound_only:
            say(
                f"{counted(found.sound_only, 'video')} "
                f"{either(found.sound_only, 'shares', 'share')} only the sound with "
                f'{either(found.sound_only, "its", "their")} group ("sound only"): look at '
                f"{either(found.sound_only, 'it', 'them')} before removing anything."
            )
        if found.unreadable:
            say(f"{counted(found.unreadable, 'video')} could not be read.")
    list_groups("videos", SIMILAR_VIDEO, limit, show_all, {"videos": fields_of(found)})
    finish(int(ExitCode.PARTIAL) if found.has_issues else 0)


@click.command(cls=Leaf)
@click.option("--limit", type=click.IntRange(min=1), default=DEFAULT_LIMIT, show_default=True)
@click.option("--all", "show_all", is_flag=True, help="List every group.")
def clips(limit: int, show_all: bool) -> None:
    """Find clips cut out of longer videos, and where in the long video each one is.

    The long video is kept; a clip is never marked for removal by itself (it may be the part
    someone shared): you decide. Needs ffmpeg. Nothing is changed on disk.
    """
    try:
        with open_library() as library, job_context() as job:
            found: ClipSummary = library.find_clips(job)
            config = library.directory / "config.toml"
    except JobCancelled:
        cancelled("clips")
        return
    if not env_of().json:
        if found.unavailable_reason is not None:
            tools_missing(found.unavailable_reason, found.unavailable, config)
        out(
            f"{counted(found.clips, 'clip')} of "
            f"{counted(found.groups, 'longer video')} among "
            f"{counted(found.videos, 'video')}; {human_size(found.reclaimable_bytes)} in the clips."
        )
        if found.unreadable:
            say(f"{counted(found.unreadable, 'video')} could not be read.")
    list_groups("clips", VIDEO_CLIP, limit, show_all, {"clips": fields_of(found)})
    finish(int(ExitCode.PARTIAL) if found.has_issues else 0)
