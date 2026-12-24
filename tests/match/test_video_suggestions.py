"""Suggestions for video groups, from stored evidence and metadata: no ffmpeg needed.

The groups are stored as the matchers store them, members ordered by distance, so a member
at distance 0 comes before the centre when its id is lower: suggestions must find the centre
and the sound-only members by their evidence.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from mediasift.actions.plan import build_plan
from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileRecord,
    FileStatus,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    Root,
)
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.jobs.context import JobContext
from mediasift.keeper import default_engine
from mediasift.match.decisions import (
    FULL_VIDEO_REASON,
    SOUND_ONLY_REASON,
    Roles,
    clock_text,
    range_text,
    suggest_keepers,
)
from tests.match.library import Library

SD, HD, FULL_HD = (640, 360), (1280, 720), (1920, 1080)


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "videos")


def write_videos(
    lib: Library, root: Root, specs: Mapping[str, tuple[tuple[int, int], int, float]]
) -> dict[str, FileRecord]:
    """Files named as given (bytes only) with stored metadata: size, bit rate, seconds."""
    for index, name in enumerate(specs):
        path = root.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes([index]) * (1000 + index))
    records = lib.index(root)
    MetadataRepo(lib.db).put_many(
        MetadataValue(
            records[name].id,
            "video",
            1,
            MediaMetadata(
                width=size[0],
                height=size[1],
                codec="h264",
                bitrate=bitrate,
                duration_ms=round(seconds * 1000),
            ),
            records[name].signature.size,
            records[name].signature.mtime_ns,
        )
        for name, (size, bitrate, seconds) in specs.items()
    )
    return records


def store(
    lib: Library,
    kind: MatchKind,
    records: Mapping[str, FileRecord],
    members: list[tuple[str, float, dict[str, Any]]],
) -> int:
    group = MatchGroup(
        kind,
        tuple(MatchMember(records[name].id, distance, ev) for name, distance, ev in members),
    )
    MatchesRepo(lib.db).replace_run(kind, [group], matcher="test", matcher_version=1)
    return next(MatchesRepo(lib.db).iter_groups(kind)).id


def suggest(lib: Library, kind: MatchKind) -> dict[str, tuple[Choice, str]]:
    suggest_keepers(lib.db, kind, JobContext(), engine=default_engine(kind))
    group = next(MatchesRepo(lib.db).iter_groups(kind))
    records = lib.files.get_many(m.file_id for m in group.members)
    return {
        records[file_id].rel_path.as_posix(): (d.choice, d.reason)
        for file_id, d in MatchesRepo(lib.db).decisions(group.id).items()
    }


def decide(lib: Library, group_id: int, record: FileRecord, choice: Choice) -> None:
    MatchesRepo(lib.db).set_decisions(
        [Decision(group_id, record.id, choice, DecisionSource.USER, "mine")]
    )


# --------------------------------------------------------------------------- whole videos

PICTURE = {"by": "picture", "agree": 1.0, "samples": 20}
SOUND = {"by": "sound", "same_sound": True, "sound_ber": 0.1}


@pytest.fixture
def copies(lib: Library, root: Root) -> tuple[int, dict[str, FileRecord]]:
    """A sound-only member with the best picture metadata, stored before the centre."""
    records = write_videos(
        lib,
        root,
        {
            "a mirrored.mp4": (FULL_HD, 20_000_000, 30.0),
            "b original.mp4": (HD, 8_000_000, 30.0),
            "c shared.mp4": (SD, 1_000_000, 30.0),
        },
    )
    group = store(
        lib,
        MatchKind.SIMILAR_VIDEO,
        records,
        [
            ("b original.mp4", 0.0, {"centre": True}),
            ("c shared.mp4", 0.0, PICTURE),
            ("a mirrored.mp4", 1.0, SOUND),
        ],
    )
    return group, records


def test_a_sound_only_member_is_never_kept_or_removed(
    lib: Library, copies: tuple[int, dict[str, FileRecord]]
) -> None:
    found = suggest(lib, MatchKind.SIMILAR_VIDEO)
    choice, reason = found["b original.mp4"]
    assert choice is Choice.KEEP and reason.startswith("kept: higher resolution (1280×720)")
    assert found["c shared.mp4"] == (Choice.REMOVE, "duplicate of b original.mp4")
    assert found["a mirrored.mp4"] == (Choice.UNDECIDED, SOUND_ONLY_REASON)


def test_the_best_picture_copy_is_kept_even_when_not_the_centre(
    lib: Library, copies: tuple[int, dict[str, FileRecord]]
) -> None:
    group, records = copies
    decide(lib, group, records["b original.mp4"], Choice.REMOVE)
    found = suggest(lib, MatchKind.SIMILAR_VIDEO)
    assert found["c shared.mp4"][0] is Choice.KEEP
    assert found["b original.mp4"] == (Choice.REMOVE, "mine")
    assert found["a mirrored.mp4"] == (Choice.UNDECIDED, SOUND_ONLY_REASON)


def test_a_sound_only_member_the_user_keeps_stays_kept_but_is_not_the_keeper(
    lib: Library, copies: tuple[int, dict[str, FileRecord]]
) -> None:
    group, records = copies
    decide(lib, group, records["a mirrored.mp4"], Choice.KEEP)
    found = suggest(lib, MatchKind.SIMILAR_VIDEO)
    assert found["a mirrored.mp4"] == (Choice.KEEP, "mine")
    assert found["b original.mp4"][0] is Choice.KEEP
    assert found["c shared.mp4"] == (Choice.REMOVE, "duplicate of b original.mp4")


def test_no_suggestion_when_every_picture_copy_is_ruled_out(
    lib: Library, copies: tuple[int, dict[str, FileRecord]]
) -> None:
    group, records = copies
    for name in ("b original.mp4", "c shared.mp4"):
        decide(lib, group, records[name], Choice.UNDECIDED)
    summary = suggest_keepers(
        lib.db,
        MatchKind.SIMILAR_VIDEO,
        JobContext(),
        engine=default_engine(MatchKind.SIMILAR_VIDEO),
    )
    assert (summary.groups, summary.skipped, summary.stored) == (1, 1, 0)


# --------------------------------------------------------------------------- clips


@pytest.fixture
def clips(lib: Library, root: Root) -> tuple[int, dict[str, FileRecord]]:
    """A clip that agrees everywhere (distance 0, stored first: lower id) and looks better."""
    records = write_videos(
        lib,
        root,
        {
            "a clip.mp4": (FULL_HD, 20_000_000, 15.0),
            "b long.mp4": (SD, 1_000_000, 95.0),
            "c other clip.mp4": (SD, 1_000_000, 5.0),
        },
    )
    group = store(
        lib,
        MatchKind.VIDEO_CLIP,
        records,
        [
            ("b long.mp4", 0.0, {"centre": True, "duration": 95.0}),
            ("a clip.mp4", 0.0, {"start": 12.2, "end": 27.4, "agreed": 1.0}),
            ("c other clip.mp4", 0.1, {"start": 61.0, "end": 66.0, "agreed": 0.9}),
        ],
    )
    return group, records


def test_stored_clip_members_come_back_before_the_centre(
    lib: Library, clips: tuple[int, dict[str, FileRecord]]
) -> None:
    _, records = clips
    group = next(MatchesRepo(lib.db).iter_groups(MatchKind.VIDEO_CLIP))
    assert group.members[0].file_id == records["a clip.mp4"].id
    roles = Roles.of(group)
    assert roles.centre == records["b long.mp4"].id
    assert roles.ranges == {
        records["a clip.mp4"].id: (12.2, 27.4),
        records["c other clip.mp4"].id: (61.0, 66.0),
    }


def test_the_long_video_is_kept_and_clips_are_left_to_the_user(
    lib: Library, clips: tuple[int, dict[str, FileRecord]]
) -> None:
    assert suggest(lib, MatchKind.VIDEO_CLIP) == {
        "b long.mp4": (Choice.KEEP, FULL_VIDEO_REASON),
        "a clip.mp4": (Choice.UNDECIDED, "a part of b long.mp4, 0:12–0:27"),
        "c other clip.mp4": (Choice.UNDECIDED, "a part of b long.mp4, 1:01–1:06"),
    }


def test_a_clip_the_user_keeps_does_not_replace_the_long_video(
    lib: Library, clips: tuple[int, dict[str, FileRecord]]
) -> None:
    group, records = clips
    decide(lib, group, records["a clip.mp4"], Choice.KEEP)
    found = suggest(lib, MatchKind.VIDEO_CLIP)
    assert found["b long.mp4"] == (Choice.KEEP, FULL_VIDEO_REASON)
    assert found["a clip.mp4"] == (Choice.KEEP, "mine")


def test_no_suggestion_when_the_user_removes_the_long_video(
    lib: Library, clips: tuple[int, dict[str, FileRecord]]
) -> None:
    group, records = clips
    decide(lib, group, records["b long.mp4"], Choice.REMOVE)
    found = suggest(lib, MatchKind.VIDEO_CLIP)
    assert all(reason == "mine" for _, reason in found.values())


def test_without_the_long_video_no_clip_goes(
    lib: Library, clips: tuple[int, dict[str, FileRecord]]
) -> None:
    """Even when the user keeps one clip and removes another: what they show is only there."""
    group, records = clips
    _, *some = sorted(name for name in records if "clip" in name)
    decide(lib, group, records["a clip.mp4"], Choice.KEEP)
    for name in some:
        decide(lib, group, records[name], Choice.REMOVE)
    assert build_plan(lib.db, kind=MatchKind.VIDEO_CLIP).items
    lib.files.set_status([records["b long.mp4"].id], FileStatus.MISSING)
    assert list(MatchesRepo(lib.db).iter_groups(MatchKind.VIDEO_CLIP)) == []
    plan = build_plan(lib.db, kind=MatchKind.VIDEO_CLIP)
    assert (plan.items, [w.code for w in plan.warnings]) == ((), ["outdated"])


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0.0, "0:00"), (7.4, "0:07"), (7.5, "0:08"), (750.0, "12:30"), (3723.0, "1:02:03")],
)
def test_clock_text(seconds: float, text: str) -> None:
    assert clock_text(seconds) == text


def test_range_text() -> None:
    assert range_text(12.2, 27.4) == "0:12–0:27"
