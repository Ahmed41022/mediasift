"""Precision and recall of near-duplicate pictures on a generated set, kept as regression tests.

Every original gets every variant of the test kit; unrelated scenes, shuffled tiles, text
pages and plain pictures are the negatives. Recall: the share of variants that land in their
original's group. Precision: the share of pairs inside groups that really belong together.
The floors are in floors.json; a drop below one fails here and needs a logged decision.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.core.types import MatchKind
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.jobs.context import JobContext
from mediasift.match.similar import PRESETS, SimilarImageMatcher
from tests.match.library import Library
from tests.media.images import (
    VARIANTS,
    distinct_scenes,
    flat_image,
    same_palette_shuffled,
    save_jpeg,
    scene,
    text_page,
)

SEEDS = range(300, 308)
SIZE = (400, 300)
FLOORS = json.loads((Path(__file__).with_name("floors.json")).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def labelled(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[Library, dict[str, int], dict[int, str]]]:
    """A library of originals, variants and negatives, ids by name, the label of every file."""
    base = tmp_path_factory.mktemp("quality")
    db = Database.open(base / "library")
    library = Library(db)
    root = library.add_root(base / "pictures")
    names: dict[str, str] = {}
    for seed in SEEDS:
        original = scene(seed, SIZE)
        save_jpeg(original, root.path / f"s{seed}" / "original.jpg", quality=92)
        names[f"s{seed}/original.jpg"] = f"s{seed}"
        for variant, make in VARIANTS.items():
            encoded = make(original)
            rel = f"s{seed}/{variant}{encoded.ext}"
            (root.path / rel).write_bytes(encoded.data)
            names[rel] = f"s{seed}"
    negatives = {
        **{f"n/scene{n}.jpg": img for n, img in enumerate(distinct_scenes(6, 900, SIZE))},
        **{f"n/shuffled{s}.jpg": same_palette_shuffled(s, SIZE) for s in SEEDS},
        **{f"n/text{n}.jpg": text_page(n, SIZE) for n in range(4)},
        "n/flat_dark.jpg": flat_image((12, 12, 14), SIZE),
        "n/flat_grey.jpg": flat_image((128, 128, 128), SIZE),
    }
    for rel, image in negatives.items():
        save_jpeg(image, root.path / rel, quality=90)
        names[rel] = rel
    records = library.index(root)
    ids = {rel: records[rel].id for rel in names}
    yield library, ids, {ids[rel]: label for rel, label in names.items()}
    db.close()


def measure(
    library: Library, by_name: dict[str, int], labels: dict[int, str], preset: str
) -> dict[str, float]:
    SimilarImageMatcher(library.db, threshold=preset, workers=2).run(JobContext())
    groups = [
        [m.file_id for m in g.members]
        for g in MatchesRepo(library.db).iter_groups(MatchKind.SIMILAR_IMAGE)
    ]
    group_of = {file_id: n for n, members in enumerate(groups) for file_id in members}
    pairs = [pair for members in groups for pair in itertools.combinations(members, 2)]
    right = sum(1 for a, b in pairs if labels[a] == labels[b])
    numbers = {"precision": right / len(pairs) if pairs else 1.0}
    for variant in VARIANTS:
        found = 0
        for seed in SEEDS:
            original = by_name[f"s{seed}/original.jpg"]
            copy = next(i for n, i in by_name.items() if n.startswith(f"s{seed}/{variant}."))
            found += original in group_of and group_of.get(copy) == group_of[original]
        numbers[f"recall:{variant}"] = found / len(SEEDS)
    return numbers


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_quality_does_not_drop(
    labelled: tuple[Library, dict[str, int], dict[int, str]], preset: str
) -> None:
    library, by_name, labels = labelled
    floors = FLOORS["similar_image"][preset]
    numbers = measure(library, by_name, labels, preset)
    print(f"\n{preset}: " + ", ".join(f"{k}={v:.3f}" for k, v in sorted(numbers.items())))
    assert numbers["precision"] >= floors["precision"], numbers
    for key, value in numbers.items():
        if key.startswith("recall:"):
            floor = floors["recall_screenshot" if key == "recall:screenshot" else "recall"]
            assert value >= floor, (key, value, numbers)
