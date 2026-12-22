"""The words of the Rules page.

The library's titles, sentences and costs are English; the window has its own copy of each, by
the rule's ``code``, so that they are translated like every other text. A test fails when the
library's words and these differ, or when a rule has none.
"""

from __future__ import annotations

from collections.abc import Callable

from mediasift.api import (
    AUDIO_TAGS,
    BURST,
    EXACT,
    VIDEO_CLIP,
    KeptFile,
    RuleExample,
    RuleInfo,
    RulePreview,
    SuggestInfo,
)
from mediasift.gui.i18n import isolate_in_rtl, rule_title, tr
from mediasift.gui.reasons import reason_text
from mediasift.gui.rules.draft import FolderRow, shown_name

Words = tuple[str, str]
"""A rule's sentence and cost (empty when turning it off cannot cost a file)."""


def _any_kind() -> dict[str, Callable[[], Words]]:
    return {
        "read_only": lambda: (
            tr("A file in a read-only folder is kept first."),
            "",
        ),
        "avoid_folder": lambda: (
            tr(
                "A file in a folder of copies, such as a chat app's or {downloads}, is given up "
                "first.",
                downloads="Downloads",
            ),
            "",
        ),
        "prefer_folder": lambda: (
            tr(
                "A file in a folder where originals live, such as {camera} or {pictures}, is "
                "kept first.",
                camera="Camera",
                pictures="Pictures",
            ),
            "",
        ),
        "root_rank": lambda: (
            tr("A file in the library folder with the higher rank is kept first."),
            "",
        ),
        "hard_link": lambda: (
            tr(
                "A file that has other names (hard links) is kept first: removing one frees "
                "nothing."
            ),
            "",
        ),
        "name": lambda: (
            tr(
                "A name given by a camera, a recorder or an app comes before one that marks a copy."
            ),
            "",
        ),
        "oldest": lambda: (
            tr("The file taken first, or else changed first, is kept."),
            "",
        ),
        "shallow_path": lambda: (
            tr("A file near the top of its folder is kept before a buried one."),
            "",
        ),
    }


def _pictures() -> dict[str, Callable[[], Words]]:
    return {
        "lesser_copy": lambda: (
            tr(
                "A picture that is clearly better in one thing and worse in nothing is kept, "
                "wherever it lies."
            ),
            tr("A good folder, name and date together can then win over the better picture."),
        ),
        "resolution": lambda: (
            tr("The picture with more pixels is kept."),
            "",
        ),
        "jpeg_quality": lambda: (
            tr("The less compressed {format} is kept.", format="JPEG"),
            "",
        ),
        "sharpness": lambda: (tr("The sharper picture is kept."), ""),
        "metadata": lambda: (
            tr("The picture that still has its date, camera and place is kept."),
            "",
        ),
        "bytes_per_pixel": lambda: (
            tr("The {format} that stores more for each pixel is kept.", format="JPEG"),
            "",
        ),
        "exposure": lambda: (
            tr("The picture with fewer burnt-out and pitch-black parts is kept."),
            "",
        ),
        "format": lambda: (
            tr("Camera raw, {formats} come before {others}.", formats=_STILL, others=_SMALL),
            "",
        ),
    }


_STILL, _SMALL = "HEIC, PNG and TIFF", "JPEG and WebP"


def _videos() -> dict[str, Callable[[], Words]]:
    return {
        "sound_track": lambda: (
            tr("A video with its sound comes before a silent copy."),
            tr("A silent copy can then be kept; one with sound is still left for you to decide."),
        ),
        "video_resolution": lambda: (
            tr("The larger picture is kept, unless it was only blown up from a smaller one."),
            tr(
                "A copy scaled down for sharing can then be kept instead of the full-size original."
            ),
        ),
        "frame_rate": lambda: (
            tr("A video with twice the pictures a second is kept."),
            tr("A copy that lost half of its motion can then be kept."),
        ),
        "colour": lambda: (
            tr(
                "A video with {hdr} or 10-bit colour comes before a copy made for older screens.",
                hdr="HDR",
            ),
            tr(
                "A copy that lost its {hdr} colour, which cannot be brought back, can then be "
                "kept.",
                hdr="HDR",
            ),
        ),
        "bitrate": lambda: (
            tr("The video with clearly more bits a second is kept, made comparable across codecs."),
            tr("A copy squeezed hard by a chat app can then be kept instead of the original."),
        ),
        "video_facts": lambda: (
            tr("The video that still has its camera, place and date is kept."),
            tr("The copy that is kept may then no longer say when and where it was taken."),
        ),
        "video_length": lambda: (
            tr("A video that is longer by half a second or more is kept."),
            tr("A copy with a piece cut off, up to a second, can then be kept."),
        ),
        "larger_picture": lambda: (
            tr("When quality is otherwise equal, the larger picture is kept."),
            tr("Which of two such files is kept is then left to folders, names and dates."),
        ),
        "more_bits": lambda: (
            tr("When quality is otherwise equal, the higher bit rate is kept."),
            tr("Which of two such files is kept is then left to folders, names and dates."),
        ),
        "duration": lambda: (
            tr("The longer video is kept, to a tenth of a second."),
            "",
        ),
    }


def _sounds() -> dict[str, Callable[[], Words]]:
    return {
        "lossless": lambda: (
            tr(
                "A lossless file ({formats}) comes before a compressed one.",
                formats="FLAC, ALAC, WAV",
            ),
            tr("An {format} can then be kept instead of the lossless original.", format="MP3"),
        ),
        "sound_quality": lambda: (
            tr(
                "The copy that kept more of the sound is kept: its bit rate, made comparable "
                "across codecs, and what is heard in it."
            ),
            tr("A copy with a poorer sound can then be kept."),
        ),
        "sound_tags": lambda: (
            tr("The copy with more usable tags and a cover is kept."),
            tr("A copy that no longer says what it is can then be kept."),
        ),
    }


_RULES = {**_any_kind(), **_pictures(), **_videos(), **_sounds()}


def rule_words(rule: RuleInfo) -> tuple[str, str, str]:
    """The title, sentence and cost of a rule in the language in use; the library's own words
    for a rule this window does not know. The titles are the ones every page shows."""
    title = rule_title(rule.code, rule.title)
    words = _RULES.get(rule.code)
    if words is None:
        return title, rule.text, rule.cost
    text, cost = words()
    return title, text, cost if rule.cost else ""


def why_fixed(rule: RuleInfo) -> str:
    """Why a rule cannot be changed."""
    if rule.code == "read_only":
        return tr("a file there cannot be removed anyway, so it has to be the one that stays")
    if rule.code == "duration":
        return tr("the other files are parts of the longest video")
    return rule.why_fixed


def kind_note(kind: str, note: str) -> str:
    """What is special about a kind of group, in the language in use."""
    if kind == EXACT:
        return tr(
            "These files hold the same data, so only their place, name and date can tell them "
            "apart."
        )
    if kind == BURST:
        return tr(
            "The rules only say which shot looks best: nothing in a burst is ever marked for "
            "removal by itself."
        )
    if kind == VIDEO_CLIP:
        return tr(
            "The full video is always kept and every clip is left for you to decide, so no rule "
            "can change anything here."
        )
    if kind == AUDIO_TAGS:
        return tr(
            "Only the tags of these files are alike: every one is left for you to decide, so no "
            "rule can change anything here."
        )
    return note


def level_title(level: str) -> str:
    titles = {
        "off": tr("Off"),
        "low": tr("Low"),
        "normal": tr("Normal"),
        "high": tr("High"),
        "first": tr("First"),
    }
    return titles.get(level, level)


def source_title(source: str) -> str:
    """Where a folder's place comes from."""
    if source == "built-in":
        return tr("built in")
    if source == "config":
        return tr("from {file}", file="config.toml")
    return tr("added by you")


def folder_line(row: FolderRow) -> str:
    """A folder of a list, with where it comes from."""
    name = shown_name(row.name)
    source = source_title(row.source)
    if row.below:
        return tr("{folder} and everything below it ({source})", folder=name, source=source)
    return tr("{folder} ({source})", folder=name, source=source)


def preview_text(preview: RulePreview) -> str:
    """What the library says would change, with its examples."""
    lines = [
        tr("Groups that would keep another file: {count}", count=preview.changed),
        tr("Groups looked at: {count}", count=preview.groups),
    ]
    if preview.other_changes:
        lines.append(
            tr(
                "Groups that keep the same files but mark others for removal: {count}",
                count=preview.other_changes,
            )
        )
    if preview.yours:
        lines.append(tr("Groups that stay as you decided them: {count}", count=preview.yours))
    if preview.unsuggested:
        lines.append(tr("Groups with no suggestion yet: {count}", count=preview.unsuggested))
    for example in preview.examples:
        lines += ["", *_example_lines(example)]
    if preview.changed > len(preview.examples):
        shown = len(preview.examples)
        lines += ["", tr("Examples shown: {shown} of {count}", shown=shown, count=preview.changed)]
    return "\n".join(lines)


def _example_lines(example: RuleExample) -> list[str]:
    lines = [
        tr("Group {number}", number=example.group_id),
        tr("Kept now:"),
        _path(example.now),
        tr("Kept then:"),
        _path(example.then),
    ]
    if example.why:
        kept = None if example.then is None else example.then.path
        lines.append(tr("Why: {reason}", reason=reason_text(example.why, kept)))
    return lines


def _path(file: KeptFile | None) -> str:
    return tr("nothing else") if file is None else isolate_in_rtl(file.path)


def suggested_text(info: SuggestInfo) -> str:
    return tr(
        "Suggested again. To keep: {keep}. To remove: {remove}. Undecided: {undecided}. Your own "
        "decisions were not changed.",
        keep=info.keep,
        remove=info.remove,
        undecided=info.undecided,
    )
