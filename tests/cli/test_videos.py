"""``mediasift videos``, ``clips`` and the video kinds of ``review``, ``apply`` and ``report``.

On the small generated library of ``video_kit``, its half-size copy renamed in Arabic.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import pytest

from mediasift.core import ffmpeg
from tests.cli.conftest import Cli
from tests.match.video_kit import CLIP, LIBRARY_COPIES, LONG, small_library
from tests.media.phone import fake_live_photo
from tests.media.video import requires_ffmpeg

F = TypeVar("F", bound=Callable[..., None])


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


ARABIC = "copies/نسخة صغيرة.mp4"
"""The half-size copy, renamed: Arabic names must show in the table and in JSON."""


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    ffmpeg.configure()
    folder = tmp_path_factory.mktemp("cli-videos")
    small_library(folder)
    os.replace(folder / LIBRARY_COPIES["half_size"], folder / ARABIC)
    return folder


@pytest.fixture
def media(source: Path, tmp_path: Path) -> Path:
    shutil.copytree(source, tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def scanned(cli_run: Cli, media: Path) -> Path:
    cli_run.run("scan", str(media))
    return media


def names(document: dict[str, Any], media: Path) -> dict[str, dict[str, Any]]:
    """The files of the only group, by path below ``media``."""
    [group] = document["groups"]
    return {Path(f["path"]).relative_to(media).as_posix(): f for f in group["files"]}


def snapshot(folder: Path) -> dict[str, bytes]:
    found = {}
    for where, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".mediasift-quarantine"]
        for name in files:
            path = Path(where) / name
            found[path.relative_to(folder).as_posix()] = path.read_bytes()
    return found


# --------------------------------------------------------------------------- finding


@needs_ffmpeg
def test_videos_json_lists_the_copies_with_their_roles(cli_run: Cli, scanned: Path) -> None:
    document = cli_run.doc("videos")
    summary = document["videos"]
    assert (summary["groups"], summary["videos"], summary["sound_only"]) == (1, 6, 1)
    assert summary["unavailable_reason"] is None
    files = names(document, scanned)
    assert set(files) == {*LIBRARY_COPIES.values(), ARABIC} - {LIBRARY_COPIES["half_size"]}
    assert [n for n, f in files.items() if f["by_sound"]] == [LIBRARY_COPIES["mirrored"]]
    assert sum(f["centre"] for f in files.values()) == 1
    arabic = files[ARABIC]
    assert (arabic["width"], arabic["height"], arabic["clip_range"]) == (80, 60, None)
    assert arabic["duration"] == pytest.approx(4.0, abs=0.2)
    # Which copy is the centre depends on near-equal distances (ffmpeg builds differ): both
    # texts are right, each for its role.
    if arabic["centre"]:
        assert arabic["match"] == "the video the others were compared with"
    else:
        assert arabic["match"].startswith("same picture in")


@needs_ffmpeg
def test_videos_table_shows_arabic_names_lengths_and_the_sound_only_mark(
    cli_run: Cli, scanned: Path
) -> None:
    result = cli_run.run("videos")
    assert "1 groups of copies among 6 videos" in result.stdout
    lines = result.stdout.splitlines()
    arabic = next(line for line in lines if "نسخة صغيرة.mp4" in line)
    assert "[0:04, 80×60]" in arabic
    mirrored = next(line for line in lines if "mirrored.mp4" in line)
    assert mirrored.endswith("sound only]")
    assert 'share only the sound with their group ("sound only")' in result.stderr


@needs_ffmpeg
def test_clips_shows_the_range_in_the_long_video(cli_run: Cli, scanned: Path) -> None:
    result = cli_run.run("clips")
    assert "1 clips of 1 longer videos among 6 videos" in result.stdout
    clip = next(line for line in result.stdout.splitlines() if "clip.mp4" in line)
    assert re.search(r"\[0:04, 160×120, clip 0:0\d–0:0\d\]", clip), clip
    long = next(line for line in result.stdout.splitlines() if "long.mp4" in line)
    assert "[0:10, 160×120, full video]" in long
    document = cli_run.doc("clips")
    files = names(document, scanned)
    start, end = files[CLIP]["clip_range"]
    assert start == pytest.approx(3.0, abs=1.0) and end == pytest.approx(7.0, abs=1.0)
    assert files[LONG]["centre"] and files[LONG]["clip_range"] is None


@needs_ffmpeg
def test_an_unreadable_video_exits_with_3(cli_run: Cli, media: Path) -> None:
    (media / "broken.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x17" * 2000)
    cli_run.run("scan", str(media))
    result = cli_run.run("videos", code=3)
    assert "1 videos could not be read." in result.stderr
    # Its problem is stored, as for pictures: the next run does not read it, or count it, again.
    assert cli_run.doc("clips")["clips"]["unreadable"] == 0


# --------------------------------------------------------------------------- review, apply


@needs_ffmpeg
def test_review_explains_and_apply_then_undo_puts_everything_back(
    cli_run: Cli, scanned: Path
) -> None:
    cli_run.run("videos")
    result = cli_run.run("review", "--kind", "similar_video", "--auto", "--explain")
    lines = result.stdout.splitlines()
    # The member's own line, not another's "duplicate of original.mp4".
    original = next(i for i, line in enumerate(lines) if re.search(r"[/\\]original\.mp4  ", line))
    assert lines[original].lstrip().startswith("KEEP")
    assert "kept: " in lines[original]
    assert "h264" in lines[original + 1] and "fps" in lines[original + 1]
    mirrored = next(line for line in lines if "mirrored.mp4" in line)
    assert mirrored.lstrip().startswith("?") and "same sound, different picture" in mirrored
    assert any("same picture in" in line for line in lines)

    before = snapshot(scanned)
    plan = cli_run.doc("apply", "--kind", "similar_video")["plan"]
    planned = {Path(f["path"]).name: f for f in plan["files"]}
    assert set(planned) == {"نسخة صغيرة.mp4", "reencoded.mp4"}
    assert all(f["goes_with"] is None and f["reason"] == "" for f in planned.values())
    assert snapshot(scanned) == before
    cli_run.run("apply", "--kind", "videos", "--yes")
    assert not (scanned / ARABIC).exists()
    cli_run.run("undo")
    assert snapshot(scanned) == before


@needs_ffmpeg
def test_a_clip_is_only_removed_when_you_decide(cli_run: Cli, scanned: Path) -> None:
    cli_run.run("clips")
    review = cli_run.doc("review", "--kind", "video_clip", "--auto")
    files = names(review, scanned)
    assert files[CLIP]["decision"] == "undecided"
    assert files[CLIP]["reason"].startswith("a part of long.mp4, 0:0")
    assert cli_run.doc("apply", "--kind", "video_clip")["plan"]["files"] == []
    before = snapshot(scanned)
    group = review["groups"][0]["id"]
    cli_run.run("review", "--kind", "clips", "--set", str(group), str(files[CLIP]["id"]), "remove")
    result = cli_run.run("apply", "--kind", "video_clip", "--yes")
    assert "Moved 1 of 1 files" in result.stdout
    cli_run.run("undo")
    assert snapshot(scanned) == before


@needs_ffmpeg
def test_reports_of_videos_and_clips(cli_run: Cli, scanned: Path, tmp_path: Path) -> None:
    cli_run.run("videos")
    cli_run.run("report", "--kind", "similar_video", "--csv", str(tmp_path / "videos.csv"))
    text = (tmp_path / "videos.csv").read_text(encoding="utf-8-sig")
    assert "sound only" in text and "نسخة صغيرة.mp4" in text
    cli_run.run("report", "--kind", "video_clip", "--html", str(tmp_path / "c.html"), code=1)
    cli_run.run("clips")
    cli_run.run("report", "--kind", "clips", "--html", str(tmp_path / "clips.html"))
    assert "full video" in (tmp_path / "clips.html").read_text(encoding="utf-8")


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
    folder = tmp_path / "phone"
    fake_live_photo(folder)  # a .MOV that nothing reads
    cli_run.run("scan", str(folder))
    for command in ("videos", "clips"):
        result = cli_run.run(command)
        assert "1 videos were not read: ffmpeg was not found at" in result.stderr
        assert "Install ffmpeg, or set [tools] ffmpeg and ffprobe in" in result.stderr
        assert result.stdout.startswith("0 ")
    document = cli_run.doc("videos")
    assert document["groups"] == [] and document["videos"]["unavailable"] == 1
    assert "[tools] ffmpeg" in document["videos"]["unavailable_reason"]
    stats = cli_run.doc("stats")
    [skipped] = stats["skipped"]
    assert (skipped["media_type"], skipped["files"]) == ("video", 1)
    assert "Not readable now: 1 video files" in cli_run.run("stats").stdout


# --------------------------------------------------------------------------- goes with


def test_apply_lists_the_movie_that_goes_with_a_still(cli_run: Cli, tmp_path: Path) -> None:
    folder = tmp_path / "phone"
    fake_live_photo(folder / "A").copy_to(folder / "B")
    cli_run.run("scan", str(folder))
    groups = cli_run.doc("dupes")["groups"]
    stills = next(g for g in groups if g["files"][0]["path"].endswith(".JPG"))
    ids = {Path(f["path"]).parent.name: f["id"] for f in stills["files"]}
    group = str(stills["id"])
    cli_run.run(
        "review", "--set", group, str(ids["A"]), "keep", "--set", group, str(ids["B"]), "remove"
    )
    result = cli_run.run("apply")
    still, movie = (str(folder / "B" / name) for name in ("IMG_0001.JPG", "IMG_0001.MOV"))
    assert f"  remove {movie}  (goes with {still})" in result.stdout
    planned = {Path(f["path"]).name: f for f in cli_run.doc("apply")["plan"]["files"]}
    assert planned["IMG_0001.MOV"]["goes_with"] == still
    assert planned["IMG_0001.MOV"]["reason"].startswith("motion part of the Live Photo")
