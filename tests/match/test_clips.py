"""ClipMatcher on generated videos: planted clips found with their range, copies at other
speeds, unrelated and whole copies left out, loops, sound evidence, cancel and caching.

The phase's done-when: a planted clip is found with its range within one second.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled
from mediasift.core.types import MatchGroup, MatchKind, MatchMember, Root
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.audio_fp import AUDIO_FP_VERSION, FEATURE_AFP
from mediasift.hashing.video import FEATURE_FRAMES, VIDEO_VERSION
from mediasift.jobs.context import CancelToken, JobContext, Progress
from mediasift.match.clips import STAGE_CLIPS, ClipMatcher, ClipResult
from tests.match.library import Library
from tests.media.ffmpeg_util import run_ffmpeg
from tests.media.video import reencode, requires_ffmpeg, scaled, scene_video, trim

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]

TOLERANCE = 1.0
"""Seconds a reported range may be off at either end (the phase's done-when)."""

LONG_SECONDS = 16.0
PLANTED = {
    # name: (start, length) in the long video
    "clip_start.mp4": (0.0, 4.0),
    "clip_middle.mp4": (5.3, 4.0),
    "clip_end.mp4": (11.6, 4.4),
    "clip_small.mp4": (7.2, 5.0),  # re-encoded at crf 32, then scaled to half size
}
LOOP_PERIOD = 3.0
LOOP_CLIP = (4.0, 4.0)

_ENCODE = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]


def at_speed(src: Path, out: Path, factor: float) -> Path:
    """``src`` played faster (factor under 1) or slower, without its sound."""
    return run_ffmpeg(["-i", str(src), "-vf", f"setpts={factor}*PTS", *_ENCODE, "-an"], out)


def looped(src: Path, out: Path, times: int) -> Path:
    """``src`` played ``times`` times in a row."""
    return run_ffmpeg(["-stream_loop", str(times - 1), "-i", str(src), *_ENCODE, "-an"], out)


def make_kit(videos: Path, work: Path) -> None:
    """The library's videos in ``videos``; steps in between in ``work``."""
    long = scene_video(videos / "long.mp4", 41, duration=LONG_SECONDS, audio=True)
    base = scene_video(work / "base.mp4", 43, duration=LOOP_PERIOD)
    jobs: dict[str, Callable[[], Path]] = {
        "copy": lambda: reencode(long, videos / "copy.mp4"),
        "fast": lambda: at_speed(long, videos / "fast.mp4", 0.8),
        "slow": lambda: at_speed(long, videos / "slow.mp4", 1.25),
        "unrelated": lambda: scene_video(videos / "unrelated.mp4", 42, duration=5.0),
        "too_short": lambda: trim(long, videos / "too_short.mp4", 3.0, 1.5),
        "loop": lambda: looped(base, videos / "loop.mp4", 4),
        "small": lambda: reencode(trim(long, work / "cut.mp4", 7.2, 5.0), work / "small.mp4"),
    }
    for name, (start, length) in PLANTED.items():
        if name != "clip_small.mp4":
            jobs[name] = partial(trim, long, videos / name, start, length)
    with ThreadPoolExecutor(6) as pool:
        done = {name: pool.submit(job) for name, job in jobs.items()}
        made = {name: future.result() for name, future in done.items()}
    scaled(made["small"], videos / "clip_small.mp4", 80)
    trim(made["loop"], videos / "loop_clip.mp4", *LOOP_CLIP)


def centre_of(group: MatchGroup) -> MatchMember:
    """The long video. Stored members come back by distance, and a clip that agrees fully
    has distance 0 like the centre, so the centre is found by its evidence."""
    (centre,) = (m for m in group.members if m.evidence.get("centre"))
    return centre


def clips_of(group: MatchGroup) -> list[MatchMember]:
    return [m for m in group.members if not m.evidence.get("centre")]


@dataclass
class Found:
    """One run over the kit: the result, the stored groups and the file ids by name."""

    result: ClipResult
    groups: list[MatchGroup]
    ids: dict[str, int]
    sizes: dict[str, int]

    def name(self, file_id: int) -> str:
        return next(name for name, known in self.ids.items() if known == file_id)

    def member(self, name: str) -> tuple[MatchGroup, MatchMember]:
        """The group a clip is a member of, and its entry; fails unless there is exactly one."""
        found = [
            (group, member)
            for group in self.groups
            for member in clips_of(group)
            if member.file_id == self.ids[name]
        ]
        assert len(found) == 1, f"{name} is a member of {len(found)} groups: {self.describe()}"
        return found[0]

    def in_any_group(self, name: str) -> bool:
        return any(m.file_id == self.ids[name] for g in self.groups for m in g.members)

    def describe(self) -> str:
        lines = []
        for group in self.groups:
            centre, members = centre_of(group), clips_of(group)
            inside = ", ".join(f"{self.name(m.file_id)} {dict(m.evidence)}" for m in members)
            lines.append(f"{self.name(centre.file_id)}: {inside}")
        return "\n".join(lines)


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("clips")
    make_kit(base / "videos", base / "work")
    return base / "videos"


@pytest.fixture(scope="module")
def found(kit: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Found]:
    ffmpeg.configure()
    with Database.open(tmp_path_factory.mktemp("clips-library") / "library") as db:
        library = Library(db)
        records = library.index(library.add_root(kit))
        result = ClipMatcher(db).run(JobContext())
        groups = list(MatchesRepo(db).iter_groups(MatchKind.VIDEO_CLIP))
        yield Found(
            result,
            groups,
            {rel: r.id for rel, r in records.items()},
            {rel: r.signature.size for rel, r in records.items()},
        )


@pytest.mark.parametrize("name", list(PLANTED))
def test_a_planted_clip_is_found_with_its_range_within_a_second(found: Found, name: str) -> None:
    group, member = found.member(name)
    start, length = PLANTED[name]
    # A whole copy of the long video holds the clip just as well; either may be the centre.
    assert found.name(centre_of(group).file_id) in {"long.mp4", "copy.mp4"}, found.describe()
    assert abs(member.evidence["start"] - start) <= TOLERANCE, found.describe()
    assert abs(member.evidence["end"] - min(LONG_SECONDS, start + length)) <= TOLERANCE
    assert member.evidence["agreed"] >= 0.8
    assert member.distance == pytest.approx(1.0 - member.evidence["agreed"], abs=1e-3)


def test_clips_of_one_long_video_form_one_group(found: Found) -> None:
    groups = {id(found.member(name)[0]) for name in PLANTED}
    assert len(groups) == 1, found.describe()
    group = found.member("clip_start.mp4")[0]
    names = {found.name(m.file_id) for m in clips_of(group)}
    assert names == set(PLANTED)
    assert sum(bool(m.evidence.get("centre")) for m in group.members) == 1
    assert group.reclaimable_bytes == sum(found.sizes[name] for name in PLANTED)
    assert group.confidence == min(m.evidence["agreed"] for m in clips_of(group))


@pytest.mark.parametrize("name", ["fast.mp4", "slow.mp4"])
def test_copies_at_another_speed_are_not_clips(found: Found, name: str) -> None:
    """Neither a member nor a container: the slowed copy is the longest video there is."""
    assert not found.in_any_group(name), found.describe()


@pytest.mark.parametrize("name", ["unrelated.mp4", "too_short.mp4", "copy.mp4", "long.mp4"])
def test_these_are_not_clips(found: Found, name: str) -> None:
    """Unrelated, shorter than the minimum, or the whole video (whole copies are 6.3's)."""
    assert not any(m.file_id == found.ids[name] for g in found.groups for m in clips_of(g)), (
        found.describe()
    )


def test_a_loop_gives_one_sane_range(found: Found) -> None:
    group, member = found.member("loop_clip.mp4")
    assert found.name(centre_of(group).file_id) == "loop.mp4"
    start, end = member.evidence["start"], member.evidence["end"]
    assert 0.0 <= start < end <= 4 * LOOP_PERIOD
    assert abs((end - start) - LOOP_CLIP[1]) <= TOLERANCE
    # Any repetition shows the same picture: the start must be the clip's within one.
    phase = (start - LOOP_CLIP[0]) % LOOP_PERIOD
    assert min(phase, LOOP_PERIOD - phase) <= TOLERANCE, found.describe()


def test_sound_is_recorded_as_evidence(found: Found) -> None:
    _, member = found.member("clip_middle.mp4")
    assert member.evidence["sound"] == "same"
    assert member.evidence["sound_offset"] == pytest.approx(5.3, abs=TOLERANCE)
    _, looped_member = found.member("loop_clip.mp4")
    assert looped_member.evidence["sound"] == "none"


def test_the_result_counts_what_was_done(found: Found) -> None:
    result = found.result
    assert result.groups == len(found.groups) == 2
    assert result.clips == len(PLANTED) + 1
    assert result.videos == len(found.ids)
    assert result.features.computed == len(found.ids)
    assert result.sound.computed == len(found.ids)
    assert result.common_samples == 0
    assert result.run.params == {"threshold": 10, "min_clip_seconds": 2.0}


# --------------------------------------------------------------------------- runs


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


def small_library(tmp_path: Path, lib: Library, kit: Path, names: list[str]) -> Root:
    folder = tmp_path / "videos"
    folder.mkdir()
    for name in names:
        shutil.copy2(kit / name, folder / name)
    root = lib.add_root(folder)
    lib.index(root)
    return root


def stored(lib: Library) -> list[tuple[int, ...]]:
    return [
        tuple(m.file_id for m in g.members)
        for g in MatchesRepo(lib.db).iter_groups(MatchKind.VIDEO_CLIP)
    ]


def test_a_second_run_computes_nothing(tmp_path: Path, lib: Library, kit: Path) -> None:
    small_library(tmp_path, lib, kit, ["long.mp4", "clip_middle.mp4"])
    first = ClipMatcher(lib.db).run(JobContext())
    assert (first.features.computed, first.sound.computed, first.clips) == (2, 2, 1)
    second = ClipMatcher(lib.db).run(JobContext())
    assert (second.features.computed, second.sound.computed) == (0, 0)
    assert second.clips == 1
    assert len(stored(lib)) == 1


def test_cancel_keeps_the_earlier_groups_and_the_features(
    tmp_path: Path, lib: Library, kit: Path
) -> None:
    root = small_library(tmp_path, lib, kit, ["long.mp4", "clip_middle.mp4"])
    ClipMatcher(lib.db).run(JobContext())
    before = stored(lib)
    assert len(before) == 1
    shutil.copy2(kit / "clip_start.mp4", root.path / "clip_start.mp4")
    new_id = lib.index(root)["clip_start.mp4"].id

    token = CancelToken()

    def cancel_when_clips_are_compared(progress: Progress) -> None:
        if progress.stage == STAGE_CLIPS:
            token.cancel()

    with pytest.raises(JobCancelled):
        ClipMatcher(lib.db).run(JobContext(token, cancel_when_clips_are_compared))
    assert stored(lib) == before
    features = FeaturesRepo(lib.db)
    assert features.get_many([new_id], FEATURE_FRAMES, VIDEO_VERSION)
    assert features.get_many([new_id], FEATURE_AFP, AUDIO_FP_VERSION)
    after = ClipMatcher(lib.db).run(JobContext())
    assert (after.features.computed, after.sound.computed) == (0, 0)
    assert after.clips == 2


@pytest.mark.parametrize("copy", ["slow.mp4", "fast.mp4"])
def test_clips_are_not_placed_in_a_copy_at_another_speed(
    tmp_path: Path, lib: Library, kit: Path, copy: str
) -> None:
    """Without the original, the copy at another speed is all there is to fit: the clips
    must still not be reported in it (they agree with it at one moment, not throughout)."""
    small_library(tmp_path, lib, kit, [copy, *PLANTED])
    result = ClipMatcher(lib.db).run(JobContext())
    assert result.clips == 0, stored(lib)
