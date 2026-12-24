"""``mediasift rules``: how the file to keep is suggested, and what you changed about it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import click

from mediasift.api import (
    KINDS,
    FolderInfo,
    JobCancelled,
    KeptFile,
    RuleChanges,
    RuleExample,
    RuleInfo,
    RulePreview,
    RuleSetInfo,
)
from mediasift.cli.common import Leaf, emit_json, env_of, open_library, out, say, show
from mediasift.cli.progress import job_context
from mediasift.cli.review import KIND_NAMES, cancelled, fields_of
from mediasift.cli.wording import counted, either
from mediasift.core import paths

KIND_TITLES = {
    "exact": "Identical files",
    "similar_image": "Similar pictures",
    "burst": "Bursts",
    "similar_video": "Copies of videos",
    "video_clip": "Clips of longer videos",
    "similar_audio": "Copies of recordings",
    "voice_note": "Copies of voice notes",
    "audio_tags": "Same tags only",
}
SOURCES = {"built-in": "", "config": "config.toml", "rules": "yours"}
FOLDER_LINES = (
    ("prefer", "Preferred folders"),
    ("avoid", "Folders to avoid"),
    ("neutral", "On neither list any more"),
)
SHOWN_EXAMPLES = 10


def parse_levels(
    ctx: click.Context, param: click.Parameter, values: tuple[str, ...]
) -> dict[str, str]:
    """``RULE=LEVEL``, repeated. The library knows which ones exist."""
    levels: dict[str, str] = {}
    for value in values:
        code, equals, level = (part.strip().lower() for part in value.partition("="))
        if not (code and equals and level):
            raise click.BadParameter(f"{value!r} is not RULE=LEVEL, such as name=low")
        if code in levels:
            raise click.BadParameter(f"{code} is given twice")
        levels[code] = level
    return levels


@click.command(cls=Leaf)
@click.option(
    "--kind",
    type=click.Choice(sorted(KIND_NAMES)),
    help="Which groups, as in review. Without it, every kind is listed in short.",
)
@click.option(
    "--set",
    "levels",
    multiple=True,
    metavar="RULE=LEVEL",
    callback=parse_levels,
    help="How much a rule counts: off, low, normal or high; off, normal or first for the rules "
    "that apply in order. normal is always the built-in rule.",
)
@click.option("--prefer", multiple=True, metavar="FOLDER", help="Keep files in this folder first.")
@click.option("--avoid", multiple=True, metavar="FOLDER", help="Give up files in it first.")
@click.option("--neutral", multiple=True, metavar="FOLDER", help="Take it off both lists.")
@click.option(
    "--folders-first/--quality-first",
    default=None,
    help="Whether your folders come before quality. The built-in order is quality first.",
)
@click.option(
    "--reset", is_flag=True, help="Go back to the built-in rules, of --kind or of every kind."
)
@click.option("--preview", is_flag=True, help="Only show what would change. Saves nothing.")
def rules(
    kind: str | None,
    levels: dict[str, str],
    prefer: tuple[str, ...],
    avoid: tuple[str, ...],
    neutral: tuple[str, ...],
    folders_first: bool | None,
    reset: bool,
    preview: bool,
) -> None:
    """Show or change the rules that suggest which file to keep.

    Changing them changes no decision by itself: run ``mediasift review --auto`` again after it.
    Your own decisions always win over the rules, and what protects files cannot be changed.

    A FOLDER is a name (Camera), a pattern (WhatsApp*) or a path (Photos/Saved). Every option but
    --kind, --reset and --preview can be repeated.
    """
    changes = RuleChanges(levels, _folders(prefer, avoid, neutral), folders_first)
    asked = bool(levels or changes.folders or folders_first is not None)
    if kind is None:
        if asked or preview:
            raise click.UsageError("say which kind of groups with --kind")
        _every_kind(reset)
        return
    chosen = KIND_NAMES[kind]
    if preview:
        _preview(chosen, changes, reset)
        return
    with open_library(write=asked or reset) as library:
        if asked:
            info = library.set_keeper_rules(chosen, changes, from_built_in=reset)
        else:
            if reset:
                library.reset_keeper_rules(chosen)
            info = library.keeper_rules(chosen)
    if env_of().json:
        emit_json("rules", {"saved": asked or reset, "rule_sets": [rules_json(info)]})
        return
    print_rules(info)
    if asked or reset:
        _saved(f"--kind {chosen} ")


def _folders(prefer: Sequence[str], avoid: Sequence[str], neutral: Sequence[str]) -> dict[str, str]:
    folders: dict[str, str] = {}
    for place, names in (("prefer", prefer), ("avoid", avoid), ("neutral", neutral)):
        for name in names:
            if folders.setdefault(name, place) != place:
                raise click.UsageError(f"{name} is given for two lists")
    return folders


def _every_kind(reset: bool) -> None:
    with open_library(write=reset) as library:
        if reset:
            library.reset_keeper_rules()
        infos = [library.keeper_rules(kind) for kind in KINDS]
    if env_of().json:
        emit_json("rules", {"saved": reset, "rule_sets": [rules_json(info) for info in infos]})
        return
    for info in infos:
        out(f"{KIND_TITLES[info.kind]} (--kind {info.kind}): {_in_short(info)}")
    if reset:
        _saved("")
    else:
        say("Add --kind to see the rules of one kind.")


def _saved(kind_option: str) -> None:
    say(f"Saved. Decisions stay as they are until you run: mediasift review {kind_option}--auto")


# --------------------------------------------------------------------------- trying


def _preview(kind: str, changes: RuleChanges, reset: bool) -> None:
    try:
        with open_library() as library, job_context() as job:
            found = library.preview_keeper_rules(kind, changes, job, from_built_in=reset)
    except JobCancelled:
        cancelled("rules")
        return
    if env_of().json:
        emit_json("rules", {"saved": False, "preview": preview_json(found)})
        return
    out(
        f"{found.changed} of {counted(found.groups, 'group')} would keep another file"
        + (f", {found.other_changes} more would change in part." if found.other_changes else ".")
    )
    if found.yours:
        stay = either(found.yours, "stays as it is", "stay as they are")
        them = either(found.yours, "it", "them")
        out(f"{found.yours} {stay} because you decided {them}.")
    if found.unsuggested:
        have = either(found.unsuggested, "has", "have")
        out(f"{found.unsuggested} {have} no suggestion yet to compare with.")
    for example in found.examples[:SHOWN_EXAMPLES]:
        out(f"  #{example.group_id}")
        out(f"    now   {_file_line(example.now)}")
        out(f"    then  {_file_line(example.then)}{f'  {example.why}' if example.why else ''}")
    if found.changed > SHOWN_EXAMPLES:
        say(f"Showing {SHOWN_EXAMPLES} of {found.changed}; --json lists up to 50.")
    say("Nothing was saved. Run it again without --preview to save the rules.")


def _file_line(file: KeptFile | None) -> str:
    return "(nothing else)" if file is None else f"[{file.file_id}] {show(file.path)}"


def preview_json(found: RulePreview) -> dict[str, Any]:
    return {**fields_of(found), "examples": [_example_json(e) for e in found.examples]}


def _example_json(example: RuleExample) -> dict[str, Any]:
    def file(kept: KeptFile | None) -> dict[str, Any] | None:
        return None if kept is None else {"id": kept.file_id, "path": show(kept.path)}

    return {
        "group": example.group_id,
        "now": file(example.now),
        "then": file(example.then),
        "why": example.why,
    }


# --------------------------------------------------------------------------- showing


def rules_json(info: RuleSetInfo) -> dict[str, Any]:
    return {
        **fields_of(info),
        "rules": [{**fields_of(rule), "levels": list(rule.levels)} for rule in info.rules],
        "folders": [fields_of(folder) for folder in info.folders],
    }


def _in_short(info: RuleSetInfo) -> str:
    if not info.editable:
        return "nothing to change"
    if not info.changed:
        return "built-in rules"
    parts = [f"{r.code}={r.level}" for r in info.rules if r.level != r.built_in_level]
    parts += [f"{f.place} {_name(f)}" for f in info.folders if f.source == "rules"]
    if info.folders_first:
        parts.append("folders first")
    return "changed: " + ", ".join(parts)


def print_rules(info: RuleSetInfo) -> None:
    """One line for each rule in the order in force, then the folders."""
    out(f"{KIND_TITLES[info.kind]} ({info.kind})" + (": changed by you" if info.changed else ""))
    if info.note:
        out(info.note)
    # Where no rule can change anything, the note says so for all that have no reason of their own.
    fixed = [r for r in info.rules if r.fixed and r.why_fixed != info.note]
    _print_part("Always first, cannot be changed:", fixed)
    if not info.editable:
        return
    free = [r for r in info.rules if not r.fixed]
    _print_part("In this order, each before everything after it:", [r for r in free if r.ordered])
    _print_part("Then these, weighed together:", [r for r in free if not r.ordered])
    out()
    for place, title in FOLDER_LINES:
        names = [_with_source(f) for f in info.folders if f.place == place]
        if names or place != "neutral":
            out(f"{title}: {', '.join(names) or 'none'}")
    out(f"Your folders come before quality: {'yes' if info.folders_first else 'no'}")
    out("Folders set here win over [keeper] in config.toml, whose lists replace the built-in ones.")


def _print_part(title: str, rules: Sequence[RuleInfo]) -> None:
    if not rules:
        return
    out()
    out(title)
    for rule in rules:
        level = "" if rule.fixed else f"{rule.level:<7} "
        out(f"  {rule.code:<17} {level}{rule.text}")
        if rule.fixed:
            out(f"  {'':<17} Why: {rule.why_fixed}.")
        if rule.level == "off" and rule.cost:
            out(f"  {'':<17} {'':<7} Off: {rule.cost}")


def _name(folder: FolderInfo) -> str:
    return paths.display_path(folder.name)


def _with_source(folder: FolderInfo) -> str:
    source = SOURCES[folder.source]
    return f"{_name(folder)} ({source})" if source else _name(folder)
