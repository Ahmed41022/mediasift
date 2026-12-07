"""Recall and precision of the clip finder on a generated set, kept as regression tests.

Three long videos of changing scenes, each with four planted clips of 4 to 6 seconds (from
the start, the middle and the end, and one re-encoded at crf 32 and scaled to half size). The
distractors: each long video played 1.25 times faster and 1.25 times slower, and unrelated
short videos.

Clips of 2 to 3 seconds are left out of this set on purpose: at two samples a second, such a
clip fits a copy of its video played 1.25 times faster or slower as well as the video
itself, and is sometimes placed in that copy (6 of 320 random clips of 2.2 to 7 seconds, on
Windows and on Linux alike, all under 3.2 s; see the docstring of ``match/clips.py``).

Recall: the share of planted clips reported inside their own long video with both ends of
the range within a second. Precision: the share of reported clips that are a planted clip
in its own long video. The floors are in floors_clips.json; a drop fails here and needs a
logged decision.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.types import MatchKind
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.jobs.context import JobContext
from mediasift.match.clips import ClipMatcher
from tests.match.library import Library
from tests.media.ffmpeg_util import requires_ffmpeg, run_ffmpeg
from tests.media.video import reencode, scaled, scene_video, trim

pytestmark = [pytest.mark.ffmpeg, pytest.mark.slow, requires_ffmpeg]

FLOORS = json.loads(Path(__file__).with_name("floors_clips.json").read_text(encoding="utf-8"))
TOLERANCE = 1.0

LONGS = {"a": (51, 16.0), "b": (52, 18.0), "c": (53, 20.0)}
"""Long videos: seed and length in seconds."""
CLIPS = {
    "a": {"start": (0.0, 4.0), "middle": (5.3, 5.0), "end": (11.4, 4.6), "small": (8.2, 4.0)},
    "b": {"start": (0.0, 6.0), "middle": (6.7, 4.0), "end": (13.5, 4.5), "small": (3.6, 5.0)},
    "c": {"start": (0.0, 4.0), "middle": (9.1, 6.0), "end": (15.6, 4.4), "small": (4.4, 4.0)},
}
"""Planted clips of each long video: start and length."""
UNRELATED = {61: 4.0, 62: 6.0, 63: 8.0, 64: 12.0}

_ENCODE = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an"]


@dataclass(frozen=True)
class Planted:
    long: str
    start: float
    end: float


def _small_clip(src: Path, cut: Path, out: Path, start: float, length: float) -> Path:
    """A clip re-encoded at crf 32, then scaled to half size."""
    return scaled(reencode(trim(src, cut, start, length), cut.with_suffix(".crf.mp4")), out, 80)


def _make(videos: Path, work: Path) -> dict[str, Planted]:
    longs = {
        name: scene_video(videos / f"{name}.mp4", seed, duration=length)
        for name, (seed, length) in LONGS.items()
    }
    jobs: dict[str, Callable[[], Path]] = {}
    planted: dict[str, Planted] = {}
    for name, long in longs.items():
        for factor, label in ((0.8, "fast"), (1.25, "slow")):
            out = videos / f"{name}_{label}.mp4"
            args = ["-i", str(long), "-vf", f"setpts={factor}*PTS", *_ENCODE]
            jobs[out.name] = partial(run_ffmpeg, args, out)
        for kind, (start, length) in CLIPS[name].items():
            out = videos / f"{name}_{kind}.mp4"
            planted[out.name] = Planted(f"{name}.mp4", start, min(LONGS[name][1], start + length))
            if kind == "small":
                jobs[out.name] = partial(_small_clip, long, work / out.name, out, start, length)
            else:
                jobs[out.name] = partial(trim, long, out, start, length)
    for seed, length in UNRELATED.items():
        out = videos / f"unrelated{seed}.mp4"
        jobs[out.name] = partial(scene_video, out, seed, duration=length)
    with ThreadPoolExecutor(6) as pool:
        for future in [pool.submit(job) for job in jobs.values()]:
            future.result()
    return planted


@dataclass
class Measured:
    recall: float
    precision: float
    report: str


@pytest.fixture(scope="module")
def measured(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Measured]:
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("clip-quality")
    planted = _make(base / "videos", base / "work")
    with Database.open(base / "library") as db:
        library = Library(db)
        records = library.index(library.add_root(base / "videos"))
        names = {record.id: rel for rel, record in records.items()}
        ClipMatcher(db, workers=2).run(JobContext())
        reported: dict[str, tuple[str, float, float]] = {}
        for group in MatchesRepo(db).iter_groups(MatchKind.VIDEO_CLIP):
            (centre,) = (m for m in group.members if m.evidence.get("centre"))
            for member in group.members:
                if member is not centre:
                    evidence = member.evidence
                    reported[names[member.file_id]] = (
                        names[centre.file_id],
                        float(evidence["start"]),
                        float(evidence["end"]),
                    )
    lines, hits, right = [], 0, 0
    for name, truth in sorted(planted.items()):
        found = reported.get(name)
        ok = (
            found is not None
            and found[0] == truth.long
            and abs(found[1] - truth.start) <= TOLERANCE
            and abs(found[2] - truth.end) <= TOLERANCE
        )
        hits += ok
        lines.append(f"{name:16} planted {truth.start:5.2f}-{truth.end:5.2f} found {found}")
    for name, (container, start, end) in sorted(reported.items()):
        expected = planted.get(name)
        right += expected is not None and expected.long == container
        if expected is None:
            lines.append(f"{name:16} NOT PLANTED, reported in {container} {start}-{end}")
    yield Measured(
        hits / len(planted), right / len(reported) if reported else 1.0, "\n".join(lines)
    )


def test_print_clip_quality(measured: Measured) -> None:
    """The table behind the floors (-s)."""
    print(f"\nrecall {measured.recall:.3f} precision {measured.precision:.3f}\n{measured.report}")


def test_recall_of_planted_clips(measured: Measured) -> None:
    assert measured.recall >= FLOORS["video_clip"]["recall"], measured.report


def test_precision_against_speed_and_unrelated_distractors(measured: Measured) -> None:
    assert measured.precision >= FLOORS["video_clip"]["precision"], measured.report
