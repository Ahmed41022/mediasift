"""Precision and recall of whole-video copies on a generated set, kept as regression tests.

Every original gets every copy of ``tests/match/video_kit.py``; unrelated scenes of the same
length, the lavfi sources, a clip of a longer video and a black video are the negatives.
Recall: the share of copies that land in their original's group (for the rotation: the copy
turned by metadata in one group with the copy whose pixels were turned). Precision: the share
of pairs inside groups that really belong together. The floors are in floors_video.json; a
drop below one fails here and needs a logged decision.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.types import MatchKind
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.jobs.context import JobContext
from mediasift.match.video import PRESETS, SimilarVideoMatcher
from tests.match.library import Library, rel_of
from tests.match.video_kit import DURATION, PICTURE_COPIES, copies, original
from tests.media.video import SOURCES, make_video, requires_ffmpeg, scene_video, trim

pytestmark = [pytest.mark.ffmpeg, pytest.mark.slow, requires_ffmpeg]

SEEDS = range(101, 111)
DISTRACTORS = range(201, 207)
FLOORS = json.loads((Path(__file__).with_name("floors_video.json")).read_text(encoding="utf-8"))

Labelled = tuple[Library, dict[str, int], dict[int, str]]


def _generate(folder: Path) -> dict[str, str]:
    """Write the set; returns the label of every file by its relative path."""
    made: dict[Path, str] = {}
    with ThreadPoolExecutor(8) as pool:
        waiting: dict[Future[Path], str] = {}
        originals = {seed: pool.submit(original, folder, seed) for seed in SEEDS}
        for seed, future in originals.items():
            src = future.result()
            made[src] = f"s{seed}"
            waiting |= dict.fromkeys(copies(pool, folder, seed, src).values(), f"s{seed}")
        for seed in DISTRACTORS:
            out = folder / "n" / f"scene{seed}.mp4"
            waiting[pool.submit(scene_video, out, seed, duration=DURATION, audio=True)] = str(seed)
        for source in SOURCES:
            out = folder / "n" / f"{source}.mp4"
            waiting[pool.submit(make_video, out, source, duration=DURATION)] = source
        dark = folder / "n" / "dark.mp4"
        waiting[pool.submit(scene_video, dark, 9, duration=DURATION, black_intro=9.0)] = "dark"
        long = scene_video(folder / "n" / "long.mp4", 300, duration=10.0, audio=True)
        made[long] = "long"
        waiting[pool.submit(trim, long, folder / "n" / "clip.mp4", 3.0, DURATION)] = "clip"
        made |= {future.result(): label for future, label in waiting.items()}
    return {rel_of(path, folder): label for path, label in made.items()}


@pytest.fixture(scope="module")
def labelled(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Labelled]:
    """A library of originals, copies and negatives, ids by name, the label of every file."""
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("video-quality")
    folder = base / "videos"
    labels = _generate(folder)
    db = Database.open(base / "library")
    library = Library(db)
    records = library.index(library.add_root(folder))
    assert set(records) == set(labels)
    ids = {rel: records[rel].id for rel in labels}
    yield library, ids, {ids[rel]: label for rel, label in labels.items()}
    db.close()


def _together(group_of: dict[int, int], a: int, b: int) -> bool:
    return a in group_of and group_of.get(b) == group_of[a]


def measure(
    library: Library, by_name: dict[str, int], labels: dict[int, str], preset: str
) -> dict[str, float]:
    SimilarVideoMatcher(library.db, threshold=preset, workers=2).run(JobContext())
    groups = [
        [m.file_id for m in g.members]
        for g in MatchesRepo(library.db).iter_groups(MatchKind.SIMILAR_VIDEO)
    ]
    group_of = {file_id: n for n, members in enumerate(groups) for file_id in members}
    pairs = [pair for members in groups for pair in itertools.combinations(members, 2)]
    right = sum(1 for a, b in pairs if labels[a] == labels[b])
    numbers = {"precision": right / len(pairs) if pairs else 1.0}
    files = {
        "reencoded": "reencoded.mp4",
        "half_size": "half.mp4",
        "mkv": "remuxed.mkv",
        "mov": "remuxed.mov",
        "30fps": "original30.mp4",
        "irregular_rate": "irregular.mp4",
        "silent": "silent.mp4",
        "mirrored": "mirrored.mp4",
    }
    assert set(files) == {*PICTURE_COPIES, "mirrored"}
    found = dict.fromkeys([*files, "rotation"], 0)
    for seed in SEEDS:
        original_id = by_name[f"s{seed}/original.mp4"]
        for variant, name in files.items():
            found[variant] += _together(group_of, original_id, by_name[f"s{seed}/{name}"])
        turned = by_name[f"s{seed}/turned.mp4"], by_name[f"s{seed}/rotated.mp4"]
        found["rotation"] += _together(group_of, *turned)
    numbers |= {f"recall:{variant}": count / len(SEEDS) for variant, count in found.items()}
    return numbers


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_quality_does_not_drop(labelled: Labelled, preset: str) -> None:
    library, by_name, labels = labelled
    floors = FLOORS["similar_video"][preset]
    numbers = measure(library, by_name, labels, preset)
    print(f"\n{preset}: " + ", ".join(f"{k}={v:.3f}" for k, v in sorted(numbers.items())))
    assert numbers["precision"] >= floors["precision"], numbers
    for key, value in numbers.items():
        if key.startswith("recall:"):
            floor = floors["recall_sound_only" if key == "recall:mirrored" else "recall"]
            assert value >= floor, (key, value, numbers)
