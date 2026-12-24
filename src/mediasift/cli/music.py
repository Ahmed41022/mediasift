"""``mediasift music`` and ``mediasift tags``: file music by its tags, see what is wrong with
them first, and fix what has a likely answer.

Moving works exactly like ``mediasift organize``, and so does fixing: a dry run unless
``--yes`` is given, every change logged first, and ``mediasift undo`` takes it back.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import click

from mediasift.api import (
    DONE,
    MUSIC_TEMPLATE,
    TAG_FIX_REASONS,
    ExitCode,
    JobCancelled,
    OrganizeFile,
    OrganizeInfo,
    OrganizePlanInfo,
    SpellingGroup,
    TagFix,
    TagFixInfo,
    TagFixPlanInfo,
    TaggedFile,
    TagReportInfo,
    TrackProblem,
    ffmpeg_problem,
)
from mediasift.cli.actions import print_problems, result_json
from mediasift.cli.common import Leaf, emit_json, env_of, finish, open_library, out, say, show
from mediasift.cli.organize import (
    SHOWN_FILES,
    folder_count,
    outcome_json,
    print_outcome,
    refusal_json,
    summary_json,
)
from mediasift.cli.progress import job_context
from mediasift.cli.videos import tools_missing
from mediasift.cli.wording import counted, either

SHOWN_LINES = 20

UNTAGGED = "untagged"
_WHY_LEFT = {  # why files of one code stay, said of one file and of several
    UNTAGGED: (
        "it has no artist, album and title (voice notes, recordings); --untagged moves it too",
        "they have no artist, album and title (voice notes, recordings); --untagged moves them too",
    ),
    "tags_unread": ("its tags could not be read", "their tags could not be read"),
}

# --- music ----------------------------------------------------------------------------


def music_json(plan: OrganizePlanInfo) -> dict[str, Any]:
    """The plan without dates: music is filed by its tags."""

    def file_json(file: OrganizeFile) -> dict[str, Any]:
        return {
            "id": file.file_id,
            "path": show(file.path),
            "destination": show(file.destination),
            "in_place": file.in_place,
            "changes": list(file.changes),
            "note": file.note,
        }

    return {
        "target": show(plan.target),
        "template": plan.template,
        "summary": {**summary_json(plan), "leftover_folders": len(plan.leftovers)},
        "files": [file_json(file) for file in plan.files],
        "refused": [refusal_json(refusal) for refusal in plan.refused],
        "leftovers": [show(folder) for folder in plan.leftovers],
    }


def print_leftovers(plan: OrganizePlanInfo) -> None:
    if not plan.leftovers:
        return
    out(
        f"{counted(len(plan.leftovers), 'folder')} where covers, lyrics or playlists "
        f"{either(len(plan.leftovers), 'stays', 'stay')} behind "
        "(only the songs are moved):"
    )
    _print_some([show(folder) for folder in plan.leftovers])


def _print_refused(plan: OrganizePlanInfo) -> None:
    """Voice notes and unread files as a count each, as there can be thousands; the rest named."""
    counts = Counter(refusal.code for refusal in plan.refused)
    for code, (one, several) in _WHY_LEFT.items():
        if counts[code]:
            stays = either(counts[code], "stays", "stay")
            why = either(counts[code], one, several)
            out(f"{counted(counts[code], 'file')} {stays}: {why}.")
    others = [
        f"{show(refusal.path)}: {refusal.message} ({refusal.code})"
        for refusal in plan.refused
        if refusal.code not in _WHY_LEFT
    ]
    if others:
        out(f"{counted(len(others), 'file')} will not be moved:")
        _print_some(others)


def print_music_plan(plan: OrganizePlanInfo) -> None:
    out(f"Target: {show(plan.target)}")
    out(f"Template: {plan.template}")
    for move in plan.moves[:SHOWN_FILES]:
        out(f"  {show(move.path)} -> {show(move.destination)}")
        for change in move.changes:
            out(f"      NAME CHANGED: {change}")
        if move.note:
            out(f"      note: {move.note}")
    if len(plan.moves) > SHOWN_FILES:
        out(f"  ... and {len(plan.moves) - SHOWN_FILES} more (use --json for all)")
    _print_refused(plan)
    print_leftovers(plan)
    out(
        f"{counted(len(plan.moves), 'file')} would move into "
        f"{counted(folder_count(plan.moves), 'folder')}; "
        f"{len(plan.in_place)} in place, {len(plan.refused)} left where they are."
    )


@click.command(cls=Leaf)
@click.argument("target", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--template",
    default=MUSIC_TEMPLATE,
    show_default=True,
    help="Where a song goes below TARGET. Also {artist}, {disc}, {genre}, {release_year}, {name}.",
)
@click.option("--root", "roots", type=int, multiple=True, metavar="N", help="Only this folder id.")
@click.option(
    "--untagged",
    is_flag=True,
    help="Also move sound files without an artist, album and title (voice notes, recordings).",
)
@click.option("--yes", is_flag=True, help="Move the files. Without it nothing changes.")
def music(target: Path, template: str, roots: tuple[int, ...], untagged: bool, yes: bool) -> None:
    """Show where songs would go by their tags (a dry run), or with --yes, move them.

    TARGET is a folder inside one of your folders; it need not exist yet. Songs go to
    TARGET/artist/album, and spellings that differ only in case or spaces share a folder. Run
    ``mediasift tags`` first to see what is missing in the tags. Only the songs are moved:
    the plan counts the folders where covers, lyrics or playlists stay behind. Nothing is
    overwritten or deleted; undo with ``mediasift undo``.
    """
    chosen_roots = list(roots) or None
    applied: OrganizeInfo | None = None
    try:
        with open_library() as library, job_context() as job:
            if yes:
                plan, applied = library.organize_music(
                    target, template, chosen_roots, untagged, job
                )
            else:
                plan = library.music_plan(target, template, chosen_roots, untagged, job)
            config = library.directory / "config.toml"
            problem = ffmpeg_problem()
    except JobCancelled:
        if env_of().json:
            emit_json("music", {"cancelled": True})
        say("Cancelled. What was moved is logged; run `mediasift undo` to put it back.")
        finish(int(ExitCode.CANCELLED))
        return
    if env_of().json:
        payload: dict[str, Any] = {"dry_run": not yes, "plan": music_json(plan)}
        payload["unavailable_reason"] = problem
        if applied is not None:
            payload |= outcome_json(applied)
        emit_json("music", payload)
    else:
        if problem is not None:
            unread = sum(1 for refusal in plan.refused if refusal.code == "tags_unread")
            tools_missing(problem, unread, config, what="sound file")
        if applied is None:
            print_music_plan(plan)
            if plan.moves:
                say("Nothing was changed. Run again with --yes to move the files.")
        elif applied.results:
            print_outcome(applied)
            print_leftovers(plan)
        else:
            _print_refused(plan)
            out("Nothing to move.")
    if applied is not None and applied.count(DONE) < len(applied.results):
        finish(int(ExitCode.PARTIAL))


# --- tags -----------------------------------------------------------------------------


def _print_some(lines: Sequence[str]) -> None:
    for line in lines[:SHOWN_LINES]:
        out(f"  {line}")
    if len(lines) > SHOWN_LINES:
        out(f"  ... and {len(lines) - SHOWN_LINES} more (use --json for all)")


def _files_json(files: Sequence[TaggedFile]) -> list[dict[str, Any]]:
    return [{"id": file.file_id, "path": show(file.path)} for file in files]


def tags_json(report: TagReportInfo) -> dict[str, Any]:
    return {
        "files": report.files,
        "unavailable_reason": report.unavailable_reason,
        "unread": _files_json(report.unread),
        "untagged": _files_json(report.untagged),
        "without_title": _files_json(report.without_title),
        "without_artist": _files_json(report.without_artist),
        "without_album": _files_json(report.without_album),
        "without_track": _files_json(report.without_track),
        "spellings": [
            {
                "field": group.field,
                "album_artist": group.album_artist,
                "one_folder": group.merged,
                "names": [{"text": s.text, "files": s.files} for s in group.spellings],
            }
            for group in report.spellings
        ],
        "tracks": [
            {
                "album_artist": album.album_artist,
                "album": album.album,
                "disc": album.disc,
                "files": album.files,
                "missing": [list(gap) for gap in album.missing],
                "repeated": list(album.repeated),
            }
            for album in report.tracks
        ],
    }


def spelling_line(group: SpellingGroup) -> str:
    names = ", ".join(f'"{s.text}" ({s.files})' for s in group.spellings)
    whose = f" of {group.album_artist}" if group.album_artist else ""
    end = "one folder all the same" if group.merged else "separate folders"
    return f"{group.field.replace('_', ' ')}{whose}: {names}: {end}"


def track_line(album: TrackProblem) -> str:
    disc = "" if album.disc is None else f", disc {album.disc}"
    facts = []
    if album.missing:
        gaps = ", ".join(f"{a}" if a == b else f"{a}–{b}" for a, b in album.missing)
        facts.append(f"missing {gaps}")
    if album.repeated:
        facts.append(f"more than once {', '.join(map(str, album.repeated))}")
    return f"{album.album_artist} - {album.album}{disc}: {'; '.join(facts)}"


def print_tags(report: TagReportInfo) -> None:
    out(f"{counted(report.files, 'sound file')} looked at.")
    if report.untagged:
        out(
            f"{len(report.untagged)} {either(len(report.untagged), 'has', 'have')} no artist, "
            "album and title (voice notes, recordings): `mediasift music` leaves "
            f"{either(len(report.untagged), 'it where it is', 'them where they are')}."
        )
    if report.unread and report.unavailable_reason is None:
        out(f"{len(report.unread)} could not be read:")
        _print_some([show(file.path) for file in report.unread])
    for what, files in (
        ("title", report.without_title),
        ("artist", report.without_artist),
        ("album", report.without_album),
        ("track number", report.without_track),
    ):
        if files:
            article = "an" if what[0] == "a" else "a"
            out(f"{counted(len(files), 'song')} without {article} {what}:")
            _print_some([show(file.path) for file in files])
    if report.spellings:
        out(f"{counted(len(report.spellings), 'name')} written in more than one way:")
        _print_some([spelling_line(group) for group in report.spellings])
    # One song of an album is not an album with gaps; --json has those too.
    albums = [album for album in report.tracks if album.files > 1]
    if albums:
        out(f"{counted(len(albums), 'album')} with missing or repeated track numbers:")
        _print_some([track_line(album) for album in albums])


# --- tags --fix -----------------------------------------------------------------------

_REASON_WORDS = {
    "encoding": "encoding: the text was read in the wrong character set",
    "spelling": "spelling: other files write the same name this way",
}


def _fix_json(fix: TagFix) -> dict[str, Any]:
    changes = [
        {"tag": name, "before": fix.before[name], "after": text, "reason": fix.reasons[name]}
        for name, text in fix.changes.items()
    ]
    return {"id": fix.file_id, "path": show(fix.path), "changes": changes}


def fix_json(plan: TagFixPlanInfo, applied: TagFixInfo | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dry_run": applied is None,
        "unavailable_reason": plan.unavailable_reason,
        "plan": {
            "summary": {"files": len(plan.fixes), "refused": len(plan.refused)},
            "files": [_fix_json(fix) for fix in plan.fixes],
            "refused": [refusal_json(refusal) for refusal in plan.refused],
        },
    }
    if applied is not None:
        payload |= {
            "session": applied.session_id,
            "state": applied.state,
            "stopped": applied.stopped,
            "not_reached": applied.not_reached,
            "results": [result_json(result) for result in applied.results],
            "problems": list(applied.problems),
        }
    return payload


def change_line(name: str, before: str, after: str, reason: str) -> str:
    """Old text beside new, quoted so that spaces at the ends show, and why."""
    alike = unicodedata.normalize("NFC", before) == unicodedata.normalize("NFC", after)
    hidden = "; it looks the same, but is stored in another form" if alike else ""
    tag = name.replace("_", " ")
    return f'{tag}: "{before}" -> "{after}"  ({_REASON_WORDS.get(reason, reason)}{hidden})'


def _print_fix_refused(plan: TagFixPlanInfo) -> None:
    if plan.refused:
        things = either(len(plan.refused), "file or folder", "files or folders")
        out(f"{len(plan.refused)} {things} cannot be fixed:")
        _print_some([f"{r.message} ({r.code})" for r in plan.refused])  # it names the file


def print_fixes(plan: TagFixPlanInfo) -> None:
    """The dry run, with what it cannot know yet and which proposals are only guesses."""
    for fix in plan.fixes[:SHOWN_FILES]:
        out(f"  [{fix.file_id}] {show(fix.path)}")
        for name, text in fix.changes.items():
            out(f"      {change_line(name, fix.before[name], text, fix.reasons[name])}")
    if len(plan.fixes) > SHOWN_FILES:
        out(f"  ... and {len(plan.fixes) - SHOWN_FILES} more (use --json for all)")
    _print_fix_refused(plan)
    out(
        f"The tags of {counted(len(plan.fixes), 'file')} would be fixed; "
        f"{len(plan.refused)} refused."
    )
    if any("spelling" in fix.reasons.values() for fix in plan.fixes):
        say("Where two spellings are used equally often, the one chosen is a guess: check them.")
    if plan.fixes:
        say(
            "Some files can turn out not to be fixable (tags_lost, unsupported): that shows only "
            "when a copy is made and compared. Such a file is left as it is."
        )
        say(
            "Nothing was changed. Run again with --yes to fix them all, or pick some with "
            "--file ID or --only."
        )


def print_fixed(plan: TagFixPlanInfo, applied: TagFixInfo) -> None:
    """The outcome; every file left as it was is named with the reason."""
    _print_fix_refused(plan)
    if applied.session_id is None:
        out("No tags to fix.")
        return
    out(
        f"Fixed the tags of {applied.count(DONE)} of {counted(len(plan.fixes), 'file')} "
        f"(session {applied.session_id})."
    )
    if applied.stopped:
        say(f"Fixing stopped: {applied.stopped}")
    if applied.not_reached:
        were = either(applied.not_reached, "was", "were")
        say(
            f"{counted(applied.not_reached, 'file')} {were} not reached. "
            "Run the command again to go on."
        )
    print_problems(applied.results, applied.problems)
    if applied.count(DONE):
        say("The originals are in the quarantine folder; `mediasift undo` brings them back.")


def _fix(roots: list[int] | None, only: str | None, files: list[int] | None, yes: bool) -> None:
    applied: TagFixInfo | None = None
    try:
        with open_library() as library, job_context() as job:
            plan = library.tag_fix_plan(roots, only, files, job)
            if yes:
                applied = library.fix_tags({fix.file_id: fix.changes for fix in plan.fixes}, job)
            config = library.directory / "config.toml"
    except JobCancelled:
        _tags_cancelled()
        return
    if env_of().json:
        emit_json("tags", fix_json(plan, applied))
    else:
        if plan.unavailable_reason is not None:
            tools_missing(plan.unavailable_reason, 0, config, what="sound file")
        if applied is None:
            print_fixes(plan)
        else:
            print_fixed(plan, applied)
    if applied is None:
        return
    if applied.state == "cancelled":
        say("Cancelled. What was fixed is logged; run `mediasift undo` to take it back.")
        finish(int(ExitCode.CANCELLED))
    if applied.count(DONE) < len(plan.fixes) or applied.stopped:
        finish(int(ExitCode.PARTIAL))


def _tags_cancelled() -> None:
    if env_of().json:
        emit_json("tags", {"cancelled": True})
    say("Cancelled. The tags read so far are kept; run again to continue.")
    finish(int(ExitCode.CANCELLED))


@click.command(cls=Leaf)
@click.option("--root", "roots", type=int, multiple=True, metavar="N", help="Only this folder id.")
@click.option("--fix", is_flag=True, help="Show fixes for the tags, old text beside new.")
@click.option(
    "--only",
    type=click.Choice(TAG_FIX_REASONS),
    help="With --fix: only text in the wrong character set, or only spellings.",
)
@click.option(
    "--file",
    "files",
    type=int,
    multiple=True,
    metavar="ID",
    help="With --fix: only this file, by its number in the list (repeat for several).",
)
@click.option(
    "--yes",
    "--apply",
    "yes",
    is_flag=True,
    help="With --fix: write the new tags. Without it nothing changes.",
)
def tags(
    roots: tuple[int, ...], fix: bool, only: str | None, files: tuple[int, ...], yes: bool
) -> None:
    """Show what is missing or uneven in the tags of your music, or with --fix, put it right.

    The report lists songs without a title, artist, album or track number, names written in
    several ways, and albums whose track numbers have gaps or repeat: what would trouble
    ``mediasift music``. It changes nothing.

    --fix proposes new text for names read in the wrong character set and for names that other
    files write another way. It is a dry run until --yes is added. Each file is then replaced
    by a checked copy with the new tags, its sound untouched, and the original goes to the
    quarantine folder; undo with ``mediasift undo``.
    """
    if fix:
        _fix(list(roots) or None, only, list(files) or None, yes)
        return
    if only or files or yes:
        raise click.UsageError("--only, --file and --yes go with --fix")
    try:
        with open_library() as library, job_context() as job:
            report = library.tag_report(list(roots) or None, job)
            config = library.directory / "config.toml"
    except JobCancelled:
        _tags_cancelled()
        return
    if env_of().json:
        emit_json("tags", tags_json(report))
        return
    if report.unavailable_reason is not None:
        tools_missing(report.unavailable_reason, len(report.unread), config, what="sound file")
    print_tags(report)
