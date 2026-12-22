"""``mediasift audio``, ``music``, ``tags`` and the sound kinds of ``review``, ``apply`` and
``report``, on the generated library of ``tests/media/sound_library.py`` (Arabic names and tags).
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import pytest

from mediasift.core import ffmpeg
from tests.actions.move_kit import everything_below, files_below
from tests.cli.conftest import Cli
from tests.media.audio import requires_ffmpeg
from tests.media.sound_library import (
    CONCERT,
    FILES,
    FLAC,
    FULL,
    HINT_TAGS,
    MP3,
    NO_END,
    NO_START,
    NOTE,
    OPUS,
    PLAIN,
    SAVED,
    SONG_TAGS,
    STUDIO,
    TALKED_OVER,
    TRIMMED,
)

F = TypeVar("F", bound=Callable[..., None])

HINT = "maybe the same song, by its tags only"


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


@pytest.fixture
def media(sound_source: Path, tmp_path: Path) -> Path:
    shutil.copytree(sound_source, tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def scanned(cli_run: Cli, media: Path) -> Path:
    cli_run.run("scan", str(media))
    return media


def by_kind(document: dict[str, Any], media: Path) -> dict[str, list[dict[str, Any]]]:
    """Per kind, each group as its files by path below ``media``."""
    found: dict[str, list[dict[str, Any]]] = {}
    for group in document["groups"]:
        files = {Path(f["path"]).relative_to(media).as_posix(): f for f in group["files"]}
        found.setdefault(group["kind"], []).append(files)
    return found


def decisions(document: dict[str, Any], media: Path) -> dict[str, str]:
    [groups] = by_kind(document, media).values()
    return {rel: file["decision"] for files in groups for rel, file in files.items()}


def line_of(text: str, rel: str) -> str:
    """The first line that is about this file (another's reason may name it too)."""
    name = Path(rel).name
    return next(line for line in text.splitlines() if f"{name}  " in line)


# --------------------------------------------------------------------------- finding


@needs_ffmpeg
def test_audio_json_has_the_three_kinds_in_one_list(cli_run: Cli, scanned: Path) -> None:
    before = files_below(scanned)
    document = cli_run.doc("audio")
    summary = document["audio"]
    assert (summary["groups"], summary["voice_groups"], summary["tag_groups"]) == (4, 1, 1)
    assert (summary["files"], summary["unavailable_reason"]) == (len(FILES), None)
    assert (document["shown"], document["more"]) == (6, False)
    assert [group["number"] for group in document["groups"]] == [1, 2, 3, 4, 5, 6]
    kinds = by_kind(document, scanned)
    assert {frozenset(files) for files in kinds["similar_audio"]} == {
        frozenset({FLAC, MP3, OPUS}),
        frozenset({FULL, TRIMMED}),
        frozenset({NO_START, NO_END}),
        frozenset({PLAIN, TALKED_OVER}),
    }
    assert [set(files) for files in kinds["voice_note"]] == [{NOTE, SAVED}]
    assert [set(files) for files in kinds["audio_tags"]] == [{STUDIO, CONCERT}]
    song = next(files for files in kinds["similar_audio"] if FLAC in files)
    assert (song[FLAC]["artist"], song[FLAC]["title"]) == (SONG_TAGS["artist"], SONG_TAGS["title"])
    assert (song[FLAC]["audio_codec"], song[FLAC]["lossless"]) == ("flac", True)
    assert sum(file["centre"] for file in song.values()) == 1
    assert files_below(scanned) == before


@needs_ffmpeg
def test_audio_table_sets_the_hints_apart(cli_run: Cli, scanned: Path) -> None:
    text = cli_run.run("audio").stdout
    head = "4 groups of copies and 1 groups of voice notes among 13 sound files; "
    assert text.startswith(head) and "could be freed" in text.splitlines()[0]
    copies, rest = text.split("Copies of voice notes:")
    voice, hints = rest.split("Only a hint, never removed by itself:")
    assert "زهرة المدائن.flac" in copies and "[0:12, FLAC, " in line_of(copies, FLAC)
    assert "PTT-20240102-WA0001.opus" in voice and "can be freed" in voice
    assert HINT in hints and "studio.mp3" in hints and "can be freed" not in hints


@needs_ffmpeg
def test_the_limit_is_for_each_kind(cli_run: Cli, scanned: Path) -> None:
    document = cli_run.doc("audio", "--limit", "1")
    kinds = [group["kind"] for group in document["groups"]]
    assert kinds == ["similar_audio", "voice_note", "audio_tags"] and document["more"] is True
    result = cli_run.run("audio", "--limit", "1")
    assert "More groups exist" in result.stderr
    assert "More groups exist" not in cli_run.run("audio", "--all").stderr


@needs_ffmpeg
def test_an_unreadable_sound_file_exits_with_3(cli_run: Cli, tmp_path: Path) -> None:
    folder = tmp_path / "music"
    folder.mkdir()
    (folder / "broken.mp3").write_bytes(b"not a song " * 200)
    cli_run.run("scan", str(folder))
    result = cli_run.run("audio", code=3)
    assert "1 sound files could not be read." in result.stderr


# --------------------------------------------------------------------------- review, apply


@needs_ffmpeg
def test_review_apply_and_undo_every_kind(cli_run: Cli, scanned: Path) -> None:
    before = files_below(scanned)
    cli_run.run("audio")
    text = cli_run.run("review", "--kind", "audio", "--auto", "--explain").stdout
    assert text.startswith("Suggested a keeper in 4 groups: 4 to keep, 3 to remove, 2 for you")
    kept = line_of(text, FLAC)
    assert kept.lstrip().startswith("KEEP") and "kept: lossless (FLAC)" in kept
    facts = text.splitlines()[text.splitlines().index(kept) + 1]
    for part in ("FLAC, lossless", "22.05 kHz", f"tags: {SONG_TAGS['artist']} - ", "has a cover"):
        assert part in facts
    assert "nearly the same sound: listen before deciding" in text
    assert "has sound the kept file lacks: check before removing" in text
    assert decisions(cli_run.doc("review", "--kind", "similar_audio"), scanned) == {
        **{FLAC: "keep", MP3: "remove", OPUS: "remove", FULL: "keep", TRIMMED: "remove"},
        **_doubtful(cli_run, scanned),
    }
    voice = cli_run.doc("review", "--kind", "voice", "--auto")
    assert decisions(voice, scanned) == {NOTE: "keep", SAVED: "remove"}

    plan = cli_run.doc("apply", "--kind", "audio")["plan"]
    planned = {Path(f["path"]).relative_to(scanned).as_posix() for f in plan["files"]}
    assert planned == {MP3, OPUS, TRIMMED}
    assert files_below(scanned) == before
    cli_run.run("apply", "--kind", "audio", "--yes")
    cli_run.run("apply", "--kind", "voice_note", "--yes")
    assert set(before) - set(files_below(scanned)) == {MP3, OPUS, TRIMMED, SAVED}
    sessions = cli_run.doc("history")["sessions"]
    for session in sessions:
        cli_run.run("undo", str(session["id"]))
    assert files_below(scanned) == before


def _doubtful(cli_run: Cli, media: Path) -> dict[str, str]:
    """The two pairs of which one is kept and the other left open, whichever it is."""
    found = decisions(cli_run.doc("review", "--kind", "audio"), media)
    pairs = [(NO_START, NO_END), (PLAIN, TALKED_OVER)]
    for pair in pairs:
        assert sorted(found[rel] for rel in pair) == ["keep", "undecided"]
    return {rel: found[rel] for pair in pairs for rel in pair}


@needs_ffmpeg
def test_nothing_is_ever_suggested_for_tag_hints(cli_run: Cli, scanned: Path) -> None:
    before = files_below(scanned)
    cli_run.run("audio")
    text = cli_run.run("review", "--kind", "tags", "--auto").stdout
    assert "nothing is suggested for them" in text and HINT in text
    assert "remove [" not in text and "KEEP" not in text
    document = cli_run.doc("review", "--kind", "audio_tags", "--auto")
    assert (document["suggested"]["keep"], document["suggested"]["remove"]) == (0, 0)
    assert decisions(document, scanned) == {STUDIO: "undecided", CONCERT: "undecided"}
    assert cli_run.doc("apply", "--kind", "tags")["plan"]["files"] == []
    cli_run.run("apply", "--kind", "tags", "--yes")
    assert files_below(scanned) == before
    # The user may still decide.
    [files] = by_kind(document, scanned)["audio_tags"]
    group = str(document["groups"][0]["id"])
    choices = [(STUDIO, "keep"), (CONCERT, "remove")]
    flags = [x for rel, c in choices for x in ("--set", group, str(files[rel]["id"]), c)]
    cli_run.run("review", "--kind", "tags", *flags)
    assert "Moved 1 of 1 files" in cli_run.run("apply", "--kind", "tags", "--yes").stdout
    cli_run.run("undo")
    assert files_below(scanned) == before


@needs_ffmpeg
def test_reports_of_the_sound_kinds(cli_run: Cli, scanned: Path, tmp_path: Path) -> None:
    refused = cli_run.run("report", "--kind", "voice", "--csv", str(tmp_path / "v.csv"), code=1)
    assert "mediasift audio" in refused.stderr
    cli_run.run("audio")
    cli_run.run("report", "--kind", "audio", "--csv", str(tmp_path / "a.csv"))
    assert SONG_TAGS["artist"] in (tmp_path / "a.csv").read_text(encoding="utf-8-sig")
    done = cli_run.run("report", "--kind", "tags", "--html", str(tmp_path / "t.html"))
    assert done.stdout == f"1 groups, {HINT}.\n"
    assert HINT_TAGS["title"] in (tmp_path / "t.html").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- music and tags


@needs_ffmpeg
def test_music_dry_run_then_yes_then_undo(cli_run: Cli, scanned: Path) -> None:
    target = scanned / "Sorted"
    everything, before = everything_below(scanned), files_below(scanned)
    result = cli_run.run("music", str(target))
    song = Path("فيروز") / "القدس في البال" / "01 زهرة المدائن.flac"
    assert f"{scanned / FLAC} -> {target / song}" in result.stdout
    assert "9 file(s) stay: they have no artist, album and title" in result.stdout
    assert "1 folder(s) where covers, lyrics or playlists stay behind" in result.stdout
    assert "4 file(s) would move into 2 folder(s); 0 in place, 9 left" in result.stdout
    assert "('' -> '')" not in result.stdout
    assert "Nothing was changed." in result.stderr
    assert everything_below(scanned) == everything

    document = cli_run.doc("music", str(target), "--yes")
    assert (document["dry_run"], document["state"], len(document["results"])) == (False, "done", 4)
    assert document["plan"]["summary"]["leftover_folders"] == 1
    assert document["plan"]["leftovers"] == [str(scanned / "Songs")]
    assert (target / song).is_file()
    assert "  music  " in cli_run.run("history").stdout
    assert cli_run.doc("history")["sessions"][0]["kind"] == "organize"
    assert "Nothing to move." in cli_run.run("music", str(target), "--yes").stdout
    cli_run.run("undo")
    assert files_below(scanned) == before


@needs_ffmpeg
def test_music_options_and_refusals(cli_run: Cli, scanned: Path, tmp_path: Path) -> None:
    target = str(scanned / "Sorted")
    everything = cli_run.doc("music", target, "--untagged", "--template", "{artist}/{name}{ext}")
    assert everything["plan"]["summary"]["files"] == len(FILES)
    assert everything["plan"]["refused"] == []
    fields = "{genre}/{disc}{track}{release_year} {name}{ext}"  # as the README and --help say
    assert cli_run.doc("music", target, "--template", fields)["plan"]["summary"]["files"] == 4
    cli_run.run("music", target, "--template", "{nothing}{ext}", code=2)
    cli_run.run("music", str(tmp_path / "elsewhere"), code=4)


@needs_ffmpeg
def test_tags_reports_and_changes_nothing(cli_run: Cli, scanned: Path) -> None:
    everything = everything_below(scanned)
    text = cli_run.run("tags").stdout
    assert text.startswith("13 sound files looked at.")
    assert "9 have no artist, album and title" in text
    assert "2 songs without an album:" in text and "2 songs without a track number:" in text
    assert "فيروز - القدس في البال: missing 2–9; more than once 1" in text
    document = cli_run.doc("tags")
    assert len(document["untagged"]) == 9 and document["without_title"] == []
    assert document["tracks"][0]["missing"] == [[2, 9]]
    assert everything_below(scanned) == everything


# --------------------------------------------------------------------------- without ffmpeg


@pytest.fixture
def without_ffmpeg(libdir: Path, tmp_path: Path) -> Iterator[None]:
    libdir.mkdir()
    missing = (tmp_path / "nowhere" / "ffmpeg.exe").as_posix()
    config = f'[tools]\nffmpeg = "{missing}"\nffprobe = "{missing}"\n'
    (libdir / "config.toml").write_text(config, encoding="utf-8")
    yield
    ffmpeg.configure()


@pytest.mark.usefixtures("without_ffmpeg")
def test_without_ffmpeg_the_commands_say_what_to_do_and_exit_0(
    cli_run: Cli, tmp_path: Path
) -> None:
    folder = tmp_path / "music"
    folder.mkdir()
    (folder / "أغنية.mp3").write_bytes(b"nothing reads this")
    cli_run.run("scan", str(folder))
    for command in (["audio"], ["tags"], ["music", str(folder / "Sorted")]):
        result = cli_run.run(*command)
        assert "1 sound files were not read: ffmpeg was not found at" in result.stderr
        assert "Install ffmpeg, or set [tools] ffmpeg and ffprobe in" in result.stderr
    assert "1 file(s) stay: their tags could not be read." in result.stdout
    document = cli_run.doc("audio")
    assert document["groups"] == [] and document["audio"]["unavailable"] == 1
    assert "Not readable now: 1 audio files" in cli_run.run("stats").stdout
