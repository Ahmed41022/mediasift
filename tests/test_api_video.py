"""Video groups through the facade: finding, members, suggestions, plans, apply and undo.

One small generated library (``video_kit.small_library``): an original with a half-size, a
re-encoded and a mirrored copy, and a long video with a clip of it. The read-only tests share
one library; the ones that move files work on a fresh copy each.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from mediasift import api
from mediasift.api import SIMILAR_VIDEO, VIDEO_CLIP, GroupInfo, Library, MemberInfo
from mediasift.core import ffmpeg
from mediasift.match.decisions import FULL_VIDEO_REASON, SOUND_ONLY_REASON
from tests.match.video_kit import (
    CLIP,
    CLIP_START,
    DURATION,
    LIBRARY_COPIES,
    LONG,
    LONG_SECONDS,
    small_library,
)
from tests.media.video import camera_video, converted, requires_ffmpeg

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]

ORIGINAL, HALF, REENCODED, MIRRORED = (
    LIBRARY_COPIES[name] for name in ("original", "half_size", "reencoded", "mirrored")
)


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generated videos, made once; tests copy them before touching anything."""
    ffmpeg.configure()
    folder = tmp_path_factory.mktemp("video-source")
    small_library(folder)
    return folder


@dataclass
class Searched:
    """An open library over a copy of the source, searched and suggested once."""

    lib: Library
    videos: api.VideoSummary
    clips: api.ClipSummary


def search(media: Path, library: Path, *, read_only: bool = False) -> Searched:
    lib = Library.open(library)
    lib.add_root(media, read_only=read_only)
    lib.scan()
    videos, clips = lib.find_videos(), lib.find_clips()
    lib.suggest(SIMILAR_VIDEO)
    lib.suggest(VIDEO_CLIP)
    return Searched(lib, videos, clips)


@pytest.fixture(scope="module")
def searched(source: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Searched]:
    """One library the read-only tests share. Searching again would drop its decisions."""
    base = tmp_path_factory.mktemp("video-found")
    shutil.copytree(source, base / "media")
    done = search(base / "media", base / "library")
    yield done
    done.lib.close()


@pytest.fixture
def found(searched: Searched) -> Library:
    return searched.lib


@pytest.fixture
def fresh(source: Path, tmp_path: Path) -> Iterator[Library]:
    """A library of its own, for a test that moves files."""
    shutil.copytree(source, tmp_path / "media")
    done = search(tmp_path / "media", tmp_path / "library")
    yield done.lib
    done.lib.close()


def only_group(lib: Library, kind: str) -> GroupInfo:
    [group] = lib.list_groups(kind).groups
    return group


def by_name(lib: Library, group: GroupInfo) -> dict[str, MemberInfo]:
    """Members by their path below the library's one folder."""
    [root] = lib.list_roots()
    return {m.path.relative_to(root.path).as_posix(): m for m in group.members}


def snapshot(folder: Path) -> dict[str, str]:
    """Every file below ``folder`` (quarantine left out) with a hash of its bytes."""
    found = {}
    for where, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".mediasift-quarantine"]
        for name in names:
            path = Path(where) / name
            digest = hashlib.blake2b(path.read_bytes(), digest_size=16).hexdigest()
            found[path.relative_to(folder).as_posix()] = digest
    return found


# --------------------------------------------------------------------------- finding


def test_find_videos_counts_the_copies_and_the_sound_only_member(searched: Searched) -> None:
    summary = searched.videos
    assert (summary.groups, summary.videos, summary.low_detail) == (1, 6, 0)
    assert summary.sound_only == 1
    assert (summary.unreadable, summary.unavailable, summary.unavailable_reason) == (0, 0, None)
    assert not summary.has_issues
    assert summary.reclaimable_bytes > 0


def test_find_clips_counts_the_clip(searched: Searched, found: Library) -> None:
    summary = searched.clips
    assert (summary.groups, summary.clips, summary.videos) == (1, 1, 6)
    assert summary.reclaimable_bytes == (found.directory.parent / "media" / CLIP).stat().st_size
    assert summary.unavailable_reason is None and not summary.has_issues


def test_a_bad_video_threshold_is_a_config_error(tmp_path: Path) -> None:
    with Library.open(tmp_path / "library") as lib, pytest.raises(api.ConfigError):
        lib.find_videos("nearly")


def test_video_members_carry_what_the_window_needs(found: Library) -> None:
    group = only_group(found, SIMILAR_VIDEO)
    members = by_name(found, group)
    assert set(members) == set(LIBRARY_COPIES.values())
    [centre] = [m for m in group.members if m.centre]
    assert group.size == centre.size
    assert [name for name, m in members.items() if m.by_sound] == [MIRRORED]
    assert "picture differs" in members[MIRRORED].match_note
    for member in group.members:
        assert member.duration == pytest.approx(DURATION, abs=0.2)
        assert member.clip_range is None
        assert member.fps == pytest.approx(15, abs=0.1)
        assert member.video_codec == "h264"
        assert member.bitrate is not None and member.bitrate > 0
    assert (members[ORIGINAL].width, members[ORIGINAL].height) == (160, 120)
    assert (members[HALF].width, members[HALF].height) == (80, 60)
    picture = [m for m in group.members if not m.centre and not m.by_sound]
    assert all(m.match_note.startswith("same picture in ") for m in picture)


def test_a_clip_member_has_its_range_in_the_long_video(found: Library) -> None:
    group = only_group(found, VIDEO_CLIP)
    members = by_name(found, group)
    long, clip = members[LONG], members[CLIP]
    assert long.centre and not clip.centre
    assert long.clip_range is None and long.match_note == "the full video"
    assert long.duration == pytest.approx(LONG_SECONDS, abs=0.2)
    assert clip.clip_range is not None
    start, end = clip.clip_range
    assert start == pytest.approx(CLIP_START, abs=1.0)
    assert end == pytest.approx(CLIP_START + DURATION, abs=1.0)
    assert clip.match_note.startswith("shows 0:0") and "of the full video" in clip.match_note
    assert not clip.by_sound and group.size == long.size


def test_the_centre_is_found_by_its_mark_not_its_place(found: Library) -> None:
    for kind in (SIMILAR_VIDEO, VIDEO_CLIP):
        group = only_group(found, kind)
        assert sum(m.centre for m in group.members) == 1


# --------------------------------------------------------------------------- suggestions


def test_the_best_copy_is_kept_and_the_sound_only_copy_left_to_the_user(found: Library) -> None:
    members = by_name(found, only_group(found, SIMILAR_VIDEO))
    decided = {name: (m.decision, m.decided_by) for name, m in members.items()}
    assert decided == {
        ORIGINAL: ("keep", "auto"),
        HALF: ("remove", "auto"),
        REENCODED: ("remove", "auto"),
        MIRRORED: ("undecided", "auto"),
    }
    # Compared with the re-encoded copy, which goes, not with the sound-only one, which stays.
    assert members[ORIGINAL].reason.startswith("kept: higher bit rate")
    assert members[HALF].reason == "duplicate of original.mp4"
    assert members[MIRRORED].reason == SOUND_ONLY_REASON


def test_an_enlarged_copy_is_seen_through_by_its_frames(tmp_path: Path) -> None:
    """The metadata cannot tell here: only a look at the frames shows that nothing was gained."""
    media = tmp_path / "media"
    for folder in ("Downloads", "Videos"):
        (media / folder).mkdir(parents=True)
    master = camera_video(tmp_path / "master.mkv", "mandelbrot", duration=6.0, grain=2)
    first = converted(master, media / "Downloads" / "film (1).mp4", rate=500_000)
    converted(first, media / "Videos" / "film.mp4", rate=400_000, size=(960, 540))
    lib = search(media, tmp_path / "library").lib
    with lib:
        members = by_name(lib, only_group(lib, SIMILAR_VIDEO))
    small, large = members["Downloads/film (1).mp4"], members["Videos/film.mp4"]
    assert small.decision == "keep"
    assert small.reason.startswith("kept: real detail at 480×270: the larger copy shows no more")
    assert (large.decision, large.reason) == ("remove", "duplicate of film (1).mp4")


def test_a_clip_is_never_removed_automatically(found: Library) -> None:
    members = by_name(found, only_group(found, VIDEO_CLIP))
    assert (members[LONG].decision, members[LONG].reason) == ("keep", FULL_VIDEO_REASON)
    clip = members[CLIP]
    assert clip.decision == "undecided"
    assert clip.reason.startswith("a part of long.mp4, 0:0")
    assert found.plan(VIDEO_CLIP).files == ()


def test_the_plan_of_the_suggestions_removes_only_picture_copies(found: Library) -> None:
    plan = found.plan(SIMILAR_VIDEO)
    assert sorted(f.path.name for f in plan.files) == ["half.mp4", "reencoded.mp4"]
    assert {keeper.name for f in plan.files for keeper in f.keepers} == {"original.mp4"}
    assert all(f.goes_with is None and f.reason == "" for f in plan.files)


# --------------------------------------------------------------------------- details, player


def test_file_details_of_a_video(found: Library) -> None:
    member = by_name(found, only_group(found, SIMILAR_VIDEO))[ORIGINAL]
    details = found.file_details(member.file_id)
    assert details.duration == pytest.approx(DURATION, abs=0.2)
    assert details.fps == pytest.approx(15, abs=0.1)
    assert (details.video_codec, details.audio_codec, details.rotation) == ("h264", "aac", 0)
    assert details.bitrate is not None and details.bitrate > 0
    assert (details.width, details.height) == (160, 120)
    assert details.companions == ()


def test_the_player_reads_a_frame_and_the_facts(found: Library) -> None:
    path = by_name(found, only_group(found, SIMILAR_VIDEO))[ORIGINAL].path
    info = api.video_info(path)
    assert info.duration == pytest.approx(DURATION, abs=0.2)
    assert (info.width, info.height, info.rotation, info.has_audio) == (160, 120, 0, True)
    assert info.fps == pytest.approx(15, abs=0.1)
    frame = api.load_video_frame(path, 1.5, max_side=80)
    assert (frame.width, frame.height) == (80, 60)
    assert len(frame.rgb) == 80 * 60 * 3
    with pytest.raises(ValueError):
        api.load_video_frame(path, -1.0)
    with pytest.raises(api.ReaderError) as refused:
        api.load_video_frame(path.with_suffix(".jpg"), 0.0)
    assert refused.value.kind == "unsupported"


def test_reports_of_video_groups(found: Library, tmp_path: Path) -> None:
    summary = found.export_report(
        csv=tmp_path / "v.csv", html=tmp_path / "v.html", kind=SIMILAR_VIDEO
    )
    assert (summary.groups, summary.files) == (1, 4)
    rows = (tmp_path / "v.csv").read_text(encoding="utf-8-sig").splitlines()
    assert "role,duration_seconds,clip_start_seconds,clip_end_seconds" in rows[0]
    roles = sorted(row.split(",")[8] for row in rows[1:])
    assert roles == ["centre", "copy", "copy", "sound only"]
    html = (tmp_path / "v.html").read_text(encoding="utf-8")
    assert "same sound, different picture" in html and "0:04" in html
    clips = found.export_report(csv=tmp_path / "c.csv", html=tmp_path / "c.html", kind=VIDEO_CLIP)
    assert clips.files == 2
    assert "clip 0:0" in (tmp_path / "c.html").read_text(encoding="utf-8")


def test_stats_skip_nothing_when_ffmpeg_is_there(found: Library) -> None:
    assert found.stats().skipped == ()


# --------------------------------------------------------------------------- apply and undo


def media_of(lib: Library) -> Path:
    [root] = lib.list_roots()
    return root.path


def test_apply_then_undo_of_a_video_group_is_the_identity(fresh: Library) -> None:
    before = snapshot(media_of(fresh))
    plan, applied = fresh.apply(SIMILAR_VIDEO)
    assert applied.count(api.DONE) == 2 == len(plan.files)
    moved = {r.path.name for r in applied.results}
    assert moved == {"half.mp4", "reencoded.mp4"}
    assert not (media_of(fresh) / HALF).exists()
    assert (media_of(fresh) / MIRRORED).exists()
    undone = fresh.undo()
    assert undone.count(api.DONE) == 2 and undone.renamed == ()
    assert snapshot(media_of(fresh)) == before


def test_a_clip_the_user_decided_is_applied_and_undone(fresh: Library) -> None:
    group = only_group(fresh, VIDEO_CLIP)
    clip = by_name(fresh, group)[CLIP]
    fresh.decide(group.id, clip.file_id, "remove")
    before = snapshot(media_of(fresh))
    plan, applied = fresh.apply(VIDEO_CLIP)
    assert [(f.path.name, [k.name for k in f.keepers]) for f in plan.files] == [
        ("clip.mp4", ["long.mp4"])
    ]
    assert applied.count(api.DONE) == 1 and not (media_of(fresh) / CLIP).exists()
    fresh.undo()
    assert snapshot(media_of(fresh)) == before


def test_a_dry_run_changes_nothing(fresh: Library) -> None:
    before = snapshot(media_of(fresh))
    plan = fresh.plan(SIMILAR_VIDEO)
    assert len(plan.files) == 2
    assert snapshot(media_of(fresh)) == before
    assert fresh.history() == ()


def test_a_video_changed_since_the_scan_is_left_alone(fresh: Library) -> None:
    changed = media_of(fresh) / REENCODED
    with changed.open("ab") as stream:
        stream.write(b"\0" * 16)
    plan, applied = fresh.apply(SIMILAR_VIDEO)
    assert [f.path.name for f in plan.files] == ["half.mp4"]
    assert any("reencoded.mp4" in warning for warning in plan.warnings)
    assert [(r.path.name, r.state) for r in applied.results] == [("half.mp4", api.DONE)]
    assert changed.exists()


def test_videos_in_a_read_only_folder_are_never_moved(source: Path, tmp_path: Path) -> None:
    shutil.copytree(source, tmp_path / "media")
    done = search(tmp_path / "media", tmp_path / "library", read_only=True)
    with done.lib as lib:
        group = only_group(lib, SIMILAR_VIDEO)
        assert {m.decision for m in group.members} <= {"keep", "undecided"}
        half = by_name(lib, group)[HALF]
        lib.decide(group.id, half.file_id, "remove")
        before = snapshot(tmp_path / "media")
        plan, applied = lib.apply(SIMILAR_VIDEO)
        assert plan.files == () and applied.results == ()
        assert any("read-only" in warning for warning in plan.warnings)
        assert snapshot(tmp_path / "media") == before


# --------------------------------------------------------------------------- without ffmpeg


@pytest.fixture
def no_ffmpeg(source: Path, tmp_path: Path) -> Iterator[Library]:
    """A library whose ``[tools]`` setting names an ffmpeg that does not exist."""
    shutil.copytree(source, tmp_path / "media")
    folder = tmp_path / "library"
    folder.mkdir()
    missing = (tmp_path / "nowhere" / "ffmpeg.exe").as_posix()
    config = f'[tools]\nffmpeg = "{missing}"\nffprobe = "{missing}"\n'
    (folder / "config.toml").write_text(config, encoding="utf-8")
    try:
        with Library.open(folder) as lib:
            lib.add_root(tmp_path / "media")
            lib.scan()
            yield lib
    finally:
        ffmpeg.configure()


def test_without_ffmpeg_videos_are_skipped_with_the_reason(no_ffmpeg: Library) -> None:
    videos = no_ffmpeg.find_videos()
    assert (videos.groups, videos.videos, videos.unavailable) == (0, 0, 6)
    assert videos.unavailable_reason is not None and "[tools] ffmpeg" in videos.unavailable_reason
    assert not videos.has_issues
    clips = no_ffmpeg.find_clips()
    assert (clips.groups, clips.clips, clips.unavailable) == (0, 0, 6)
    assert clips.unavailable_reason == videos.unavailable_reason
    assert no_ffmpeg.count_groups(SIMILAR_VIDEO).groups == 0
    [skipped] = no_ffmpeg.stats().skipped
    assert (skipped.media_type, skipped.files) == ("video", 6)
    assert "[tools] ffmpeg" in skipped.reason


def test_without_ffmpeg_the_player_says_why(no_ffmpeg: Library) -> None:
    path = media_of(no_ffmpeg) / ORIGINAL
    for call in (lambda: api.video_info(path), lambda: api.load_video_frame(path, 0.0)):
        with pytest.raises(api.ReaderError) as refused:
            call()
        assert refused.value.kind == "unavailable"
