"""``mediasift audio``: copies of one recording, copies of voice notes, and hints from tags."""

from __future__ import annotations

import click

from mediasift.api import (
    AUDIO_KINDS,
    AUDIO_TAGS,
    SIMILAR_AUDIO,
    VOICE_NOTE,
    AudioSummary,
    ExitCode,
    GroupInfo,
    JobCancelled,
    human_size,
)
from mediasift.cli.common import Leaf, emit_json, env_of, finish, open_library, out, say
from mediasift.cli.progress import job_context
from mediasift.cli.review import (
    DEFAULT_LIMIT,
    cancelled,
    fields_of,
    first_groups,
    group_json,
    print_group,
)
from mediasift.cli.videos import tools_missing
from mediasift.cli.wording import counted, either

_TITLES = {
    SIMILAR_AUDIO: "Copies of one recording:",
    VOICE_NOTE: "Copies of voice notes:",
    AUDIO_TAGS: "Only a hint, never removed by itself:",
}


def print_summary(found: AudioSummary) -> None:
    out(
        f"{counted(found.groups, 'group')} of copies and "
        f"{counted(found.voice_groups, 'group')} of voice notes among "
        f"{counted(found.files, 'sound file')}; "
        f"{human_size(found.reclaimable_bytes)} could be freed."
    )
    if found.tag_groups:
        hint = either(found.tag_groups, "is", "are")
        out(
            f"{counted(found.tag_groups, 'group')} {hint} only a hint: "
            "the same artist and title in the tags."
        )
    if found.short or found.silent:
        say(
            f"{counted(found.short + found.silent, 'file')} "
            f"{either(found.short + found.silent, 'is', 'are')} silent or too short "
            "to compare; "
            "`mediasift dupes` still finds "
            f"{either(found.short + found.silent, 'its', 'their')} exact copies."
        )
    if found.unreadable:
        say(f"{counted(found.unreadable, 'sound file')} could not be read.")


@click.command(cls=Leaf)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=DEFAULT_LIMIT,
    show_default=True,
    help="How many groups of each kind to list.",
)
@click.option("--all", "show_all", is_flag=True, help="List every group.")
def audio(limit: int, show_all: bool) -> None:
    """Find copies of songs and recordings by their sound, whatever the format or the tags.

    Lists three kinds of group: copies of one recording (``--kind audio`` in other commands),
    near-exact copies of voice notes (``--kind voice``), and, as a hint only, files whose tags
    name the same artist and title (``--kind tags``: nothing in them is ever marked for removal
    by itself). Needs ffmpeg. Nothing is changed on disk. Run ``mediasift review --kind audio
    --auto`` to get a suggested keeper in every group.
    """
    listed: dict[str, tuple[list[GroupInfo], bool]] = {}
    try:
        with open_library() as library, job_context() as job:
            found = library.find_audio(job)
            config = library.directory / "config.toml"
            for kind in AUDIO_KINDS:
                listed[kind] = first_groups(library, kind, None if show_all else limit)
    except JobCancelled:
        cancelled("audio")
        return
    more = any(following for _, following in listed.values())
    if env_of().json:
        groups = [group for picked, _ in listed.values() for group in picked]
        emit_json(
            "audio",
            {
                "audio": fields_of(found),
                "shown": len(groups),
                "more": more,
                "groups": [group_json(n, g) for n, g in enumerate(groups, start=1)],
            },
        )
    else:
        if found.unavailable_reason is not None:
            tools_missing(found.unavailable_reason, found.unavailable, config, what="sound file")
        print_summary(found)
        number = 0
        for kind, (picked, _) in listed.items():
            if picked:
                out()
                out(_TITLES[kind])
            for group in picked:
                number += 1
                print_group(number, group)
        if more:
            say("More groups exist; use --all to list them.")
    finish(int(ExitCode.PARTIAL) if found.has_issues else 0)
