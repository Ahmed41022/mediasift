"""SimilarImageMatcher on generated pictures, and star grouping on crafted features."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileRecord, MatchGroup, MatchKind, Root
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.perceptual import (
    ALL_FEATURES,
    FEATURE_AHASH,
    FEATURE_COLOUR,
    FEATURE_DHASH,
    FEATURE_PHASH,
    FEATURE_PMETA,
    FEATURE_WHASH,
    PERCEPTUAL_VERSION,
    PerceptualMeta,
    colour_distance,
)
from mediasift.jobs.context import CancelToken, JobContext, Progress
from mediasift.match.exact import ExactMatcher
from mediasift.match.similar import (
    PRESETS,
    STAGE_GROUPS,
    ImageFeatures,
    SimilarImageMatcher,
    SimilarResult,
    Thresholds,
    star_groups,
)
from tests.match.library import Library
from tests.media.images import (
    VARIANTS,
    flat_image,
    same_palette_shuffled,
    save_jpeg,
    save_png,
    scene,
    text_page,
)

SIZE = (320, 240)
SEEDS = range(15)


def test_colour_distances_are_those_of_one_pair_at_a_time() -> None:
    """The very same numbers, as they are stored and compared with a limit: near and far
    pairs, grey pictures, flat ones."""
    rng = np.random.default_rng(4)
    colour = rng.integers(0, 256, (400, 48), dtype=np.uint8)
    colour[200:300] = np.clip(colour[:100].astype(int) + rng.integers(-9, 10, (100, 48)), 0, 255)
    colour[::7, 16:] = 128 + rng.integers(-3, 5, (len(colour[::7]), 32))
    colour[::11, :16] = 90
    nothing = np.zeros(len(colour), dtype=np.uint64)
    flags = np.zeros(len(colour), dtype=np.bool_)
    ids = np.arange(len(colour), dtype=np.int64)
    features = ImageFeatures(ids, nothing, nothing, nothing, nothing, colour, flags, flags)
    a, b = rng.integers(0, 400, 3000), rng.integers(0, 400, 3000)
    a[:100], b[:100] = np.arange(100), np.arange(200, 300)
    one_by_one = [
        colour_distance(features.colour_of(x), features.colour_of(y))
        for x, y in zip(a, b, strict=True)
    ]
    assert features.colour_distances(a, b).tolist() == one_by_one


def similar(db: Database, threshold: int | str = "normal", **options: bool) -> SimilarResult:
    return SimilarImageMatcher(db, threshold=threshold, workers=2, **options).run(JobContext())


def stored_groups(db: Database) -> list[MatchGroup]:
    return list(MatchesRepo(db).iter_groups(MatchKind.SIMILAR_IMAGE))


def named_groups(db: Database, names: dict[int, str]) -> list[set[str]]:
    return [{names[m.file_id] for m in group.members} for group in stored_groups(db)]


# --- the variant set ------------------------------------------------------------------


@dataclass
class VariantLibrary:
    db: Database
    names: dict[int, str]  # file id -> "seed/variant" or "negative/what"


NEGATIVES = {
    **{f"negative/distinct{n}": scene(1000 + n, SIZE) for n in range(4)},
    **{f"negative/shuffled{n}": same_palette_shuffled(n, SIZE) for n in range(3)},
    **{f"negative/text{n}": text_page(n, SIZE) for n in range(4)},
    "negative/flat_dark": flat_image(size=SIZE),
    "negative/flat_dark_again": flat_image((14, 13, 15), SIZE),
    "negative/flat_grey": flat_image((128, 128, 128), SIZE),
}


@pytest.fixture(scope="module")
def variants(tmp_path_factory: pytest.TempPathFactory) -> Iterator[VariantLibrary]:
    """Every variant of 15 scenes, with negatives, features computed once."""
    top = tmp_path_factory.mktemp("variants")
    for seed in SEEDS:
        original = scene(seed, SIZE)
        save_jpeg(original, top / f"{seed}" / "original.jpg", quality=95)
        for name, make in VARIANTS.items():
            encoded = make(original)
            (top / f"{seed}" / f"{name}{encoded.ext}").write_bytes(encoded.data)
    for name, image in NEGATIVES.items():
        save_png(image, top / f"{name}.png")
    with Database.open(top / "library") as db:
        lib = Library(db)
        records = lib.index(lib.add_root(top))
        names = {r.id: rel.rsplit(".", 1)[0] for rel, r in records.items()}
        yield VariantLibrary(db, names)


def family(name: str) -> str:
    return name.split("/")[0]


def test_every_variant_groups_with_its_original(variants: VariantLibrary) -> None:
    result = similar(variants.db)
    assert result.features.issue_count == 0
    assert result.low_detail == 3  # the flat pictures
    groups = named_groups(variants.db, variants.names)
    for seed in SEEDS:
        home = [g for g in groups if f"{seed}/original" in g]
        assert len(home) == 1, f"seed {seed}: the original is in no group"
        missing = {f"{seed}/{name}" for name in VARIANTS} - home[0]
        assert not missing, f"seed {seed}: not grouped with the original: {sorted(missing)}"
    # The screenshot was matched on its trimmed content.
    trimmed = {
        variants.names[m.file_id]
        for g in stored_groups(variants.db)
        for m in g.members
        if m.evidence.get("trimmed")
    }
    assert {f"{seed}/screenshot" for seed in SEEDS} <= trimmed


@pytest.mark.parametrize("preset", list(PRESETS))
def test_unrelated_pictures_never_group(variants: VariantLibrary, preset: str) -> None:
    similar(variants.db, preset)
    for group in named_groups(variants.db, variants.names):
        assert len({family(name) for name in group}) == 1, group
        assert not {name for name in group if name.startswith("negative/")}, group


def test_groups_carry_evidence(variants: VariantLibrary) -> None:
    result = similar(variants.db)
    groups = stored_groups(variants.db)
    assert result.groups == len(groups) == len(SEEDS)
    sizes = {r.id: r.signature.size for r in Library(variants.db).files.iter_present()}
    for group in groups:
        centre = [m for m in group.members if m.evidence.get("centre")]
        assert len(centre) == 1 and centre[0].distance == 0
        others = [m for m in group.members if not m.evidence.get("centre")]
        for member in others:
            assert set(member.evidence) == {"dhash", "phash", "whash", "colour", "trimmed"}
            assert member.distance == pytest.approx(
                (member.evidence["dhash"] + member.evidence["phash"] + member.evidence["whash"])
                / 3,
                abs=1e-3,
            )
        assert 0 < group.confidence <= 1
        member_sizes = [sizes[m.file_id] for m in group.members]
        assert group.reclaimable_bytes == sum(member_sizes) - max(member_sizes)
    assert result.reclaimable_bytes == sum(g.reclaimable_bytes for g in groups)


# --- small libraries --------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "photos")


def rel_names(lib: Library, root: Root) -> dict[int, str]:
    return {r.id: rel for rel, r in lib.records(root).items()}


def test_exact_copies_are_left_to_the_exact_matcher(lib: Library, root: Root) -> None:
    original = scene(3, SIZE)
    save_jpeg(original, root.path / "a.jpg")
    shutil.copyfile(root.path / "a.jpg", root.path / "a copy.jpg")
    (root.path / "a small.jpg").write_bytes(VARIANTS["resize_50"](original).data)
    save_jpeg(scene(4, SIZE), root.path / "b.jpg")
    shutil.copyfile(root.path / "b.jpg", root.path / "b copy.jpg")
    lib.index(root)
    ExactMatcher(lib.db).run(JobContext())
    names = rel_names(lib, root)

    # The copies meet through the smaller picture; the lone pair of copies is not a group.
    similar(lib.db)
    assert named_groups(lib.db, names) == [{"a.jpg", "a copy.jpg", "a small.jpg"}]
    (group,) = stored_groups(lib.db)
    centre = [m.file_id for m in group.members if m.evidence.get("centre")]
    assert centre == [lib.records(root)["a small.jpg"].id]

    similar(lib.db, include_exact=True)
    found = named_groups(lib.db, names)
    assert sorted(map(sorted, found)) == [
        ["a copy.jpg", "a small.jpg", "a.jpg"],
        ["b copy.jpg", "b.jpg"],
    ]


def test_flat_pictures_are_not_compared(lib: Library, root: Root) -> None:
    save_png(flat_image(size=SIZE), root.path / "dark.png")
    save_png(flat_image((13, 12, 15), SIZE), root.path / "dark2.png")
    save_jpeg(flat_image(size=SIZE), root.path / "dark.jpg")
    lib.index(root)
    result = similar(lib.db, "loose")
    assert (result.images, result.low_detail, result.groups) == (3, 3, 0)


def test_a_new_file_is_the_only_one_computed(lib: Library, root: Root) -> None:
    original = scene(5, SIZE)
    save_jpeg(original, root.path / "a.jpg")
    (root.path / "a.webp").write_bytes(VARIANTS["webp_conversion"](original).data)
    lib.index(root)
    first = similar(lib.db)
    assert (first.features.computed, first.groups) == (2, 1)

    (root.path / "a gray.jpg").write_bytes(VARIANTS["grayscale"](original).data)
    lib.index(root)
    second = similar(lib.db)
    assert second.features.computed == 1
    assert named_groups(lib.db, rel_names(lib, root)) == [{"a.jpg", "a.webp", "a gray.jpg"}]


def test_cancel_keeps_the_previous_run(lib: Library, root: Root) -> None:
    original = scene(6, SIZE)
    save_jpeg(original, root.path / "a.jpg")
    (root.path / "a.png").write_bytes(VARIANTS["png_conversion"](original).data)
    lib.index(root)
    similar(lib.db)
    before = stored_groups(lib.db)
    run = MatchesRepo(lib.db).latest_run(MatchKind.SIMILAR_IMAGE)

    (root.path / "a small.jpg").write_bytes(VARIANTS["resize_25"](original).data)
    lib.index(root)
    token = CancelToken()

    def cancel_when_grouping(progress: Progress) -> None:
        if progress.stage == STAGE_GROUPS:
            token.cancel()

    job = JobContext(token, cancel_when_grouping)
    with pytest.raises(JobCancelled):
        SimilarImageMatcher(lib.db).run(job)
    assert stored_groups(lib.db) == before
    assert MatchesRepo(lib.db).latest_run(MatchKind.SIMILAR_IMAGE) == run
    # The features computed before the cancel are kept.
    assert similar(lib.db).features.computed == 0


# --- crafted features: chaining ------------------------------------------------------------


def write_features(lib: Library, record: FileRecord, hashes: int, colour: bytes) -> None:
    """Store made-up perceptual features for a file, valid for its present state."""
    value = hashes.to_bytes(8, "big")
    meta = PerceptualMeta(False, False, (0.0, 0.0, 1.0, 1.0), 4 / 3, 40.0, value)
    values = {
        FEATURE_AHASH: value,
        FEATURE_DHASH: value,
        FEATURE_PHASH: value,
        FEATURE_WHASH: value,
        FEATURE_COLOUR: colour,
        FEATURE_PMETA: meta.to_bytes(),
    }
    assert set(values) == set(ALL_FEATURES)
    sig = record.signature
    FeaturesRepo(lib.db).put_many(
        FeatureValue(record.id, name, PERCEPTUAL_VERSION, data, sig.size, sig.mtime_ns)
        for name, data in values.items()
    )


def crafted(lib: Library, root: Root, hashes: dict[str, int]) -> dict[int, str]:
    for name in hashes:
        (root.path / name).write_bytes(name.encode())
    records = lib.index(root)
    colour = bytes(np.linspace(20, 230, 48).astype(np.uint8))
    for name, value in hashes.items():
        write_features(lib, records[name], value, colour)
    return {records[name].id: name for name in hashes}


def bits(*positions: int) -> int:
    return sum(1 << p for p in positions)


def test_similarity_does_not_chain(lib: Library, root: Root) -> None:
    """a~b and b~c (8 bits each), but a and c are 16 bits apart: never one group."""
    a = 0x0F0F_3C3C_5A5A_9999
    b = a ^ bits(*range(0, 64, 8))
    c = b ^ bits(*range(4, 64, 8))
    names = crafted(lib, root, {"a.jpg": a, "b.jpg": b, "c.jpg": c})
    result = similar(lib.db)
    assert result.confirmed == 2
    groups = named_groups(lib.db, names)
    assert len(groups) == 1 and "b.jpg" in groups[0] and len(groups[0]) == 2


def test_threshold_edges(lib: Library, root: Root) -> None:
    """Exactly at the threshold groups, one bit beyond does not."""
    a = 0x1234_5678_9ABC_DEF0
    x = ~a & (2**64 - 1)
    names = crafted(
        lib,
        root,
        {
            "a.jpg": a,
            "at.jpg": a ^ bits(*range(0, 60, 6)),
            "x.jpg": x,
            "beyond.jpg": x ^ bits(*range(0, 66, 6)),
        },
    )
    similar(lib.db, 10)
    assert named_groups(lib.db, names) == [{"a.jpg", "at.jpg"}]
    similar(lib.db, 11)
    assert sorted(map(sorted, named_groups(lib.db, names))) == [
        ["a.jpg", "at.jpg"],
        ["beyond.jpg", "x.jpg"],
    ]


# --- pure parts -------------------------------------------------------------------------


def graph(*edges: tuple[int, int, float]) -> dict[int, dict[int, float]]:
    found: dict[int, dict[int, float]] = {}
    for a, b, d in edges:
        found.setdefault(a, {})[b] = d
        found.setdefault(b, {})[a] = d
    return found


def test_star_groups_take_the_best_connected_centre_first() -> None:
    # 1-2-3-4-5 is a chain; 3 has as many neighbours as 2 and 4 but is closer to them.
    edges = graph((1, 2, 5), (2, 3, 3), (3, 4, 3), (4, 5, 5))
    stars = star_groups(edges)
    assert [(s.centre, s.members) for s in stars] == [(3, ((2, 3.0), (4, 3.0)))]


def test_star_groups_ties_go_to_the_smallest_node() -> None:
    stars = star_groups(graph((7, 8, 2), (9, 10, 2)))
    assert [(s.centre, s.members) for s in stars] == [(7, ((8, 2.0),)), (9, ((10, 2.0),))]


def test_star_members_must_be_compatible() -> None:
    edges = graph((1, 2, 1), (1, 3, 2), (1, 4, 3))
    stars = star_groups(edges, compatible=lambda a, b: {a, b} != {2, 3})
    assert [(s.centre, [m for m, _ in s.members]) for s in stars] == [(1, [2, 4])]


def test_grouping_stops_at_the_next_picture_after_a_cancel() -> None:
    edges = graph(*((1, other, 1) for other in range(2, 40)))
    cancel, asked = CancelToken(), []

    def compatible(a: int, b: int) -> bool:
        asked.append((a, b))
        cancel.cancel()
        return True

    with pytest.raises(JobCancelled):
        star_groups(edges, compatible, cancel)
    assert len(asked) == 1


def test_thresholds() -> None:
    assert Thresholds.of("strict").bits == 6
    assert Thresholds.of("normal") == Thresholds.of(10)
    loose = Thresholds.of("loose")
    assert (loose.bits, loose.candidate_bits, loose.member_bits) == (14, 18, 21)
    assert Thresholds.of(10).colour == pytest.approx(0.5)
    for bad in (-1, 33, "fuzzy"):
        with pytest.raises(ValueError):
            Thresholds.of(bad)
