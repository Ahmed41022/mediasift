"""Perceptual features: stability under the kit's variants, separation of unrelated pictures."""

from __future__ import annotations

import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageOps

from mediasift.core.types import MediaType
from mediasift.hashing import perceptual as p
from mediasift.hashing.perceptual import (
    ALL_FEATURES,
    FEATURE_COLOUR,
    FEATURE_PHASH,
    FEATURE_PMETA,
    HASH_FEATURES,
    PerceptualHasher,
    PerceptualMeta,
    colour_distance,
    compute_features,
    hamming,
    hamming_many,
    to_uint64,
    to_uint64_array,
)
from mediasift.readers.image import PillowReader
from tests.media.images import (
    SCREENSHOT_BAR,
    VARIANTS,
    distinct_scenes,
    flat_image,
    horizon_scene,
    same_palette_shuffled,
    scene,
    similar_scene,
    text_page,
    to_bytes,
)

SIZE = (480, 360)
SEEDS = range(20)
MAX_SIDE = 512
READER = PillowReader()

Features = dict[str, bytes]


def meta(features: Features) -> PerceptualMeta:
    return PerceptualMeta.from_bytes(features[FEATURE_PMETA])


def load(data: bytes, path: Path) -> Features:
    """Features of encoded bytes, read the way the library reads them."""
    path.write_bytes(data)
    return compute_features(READER.load_image(path, MAX_SIDE))


# --------------------------------------------------------------------------- measurements


@dataclass
class Distances:
    """Distances of one kind of pair: per hash, and of the colour signatures."""

    bits: dict[str, list[int]] = field(default_factory=lambda: {h: [] for h in HASH_FEATURES})
    colour: list[float] = field(default_factory=list)

    def add(self, a: Features, b: Features) -> None:
        for name in HASH_FEATURES:
            self.bits[name].append(hamming(a[name], b[name]))
        self.colour.append(colour_distance(a[FEATURE_COLOUR], b[FEATURE_COLOUR]))


@dataclass
class Measured:
    originals: dict[int, Features]
    rows: dict[str, Distances]


def _seed_features(seed: int, folder: Path) -> tuple[Features, dict[str, Features]]:
    image = scene(seed, SIZE)
    original = load(to_bytes(image, "PNG"), folder / f"{seed}.png")
    variants = {
        name: load((encoded := make(image)).data, folder / f"{seed}-{name}{encoded.ext}")
        for name, make in VARIANTS.items()
    }
    return original, variants


@pytest.fixture(scope="module")
def measured(tmp_path_factory: pytest.TempPathFactory) -> Measured:
    folder = tmp_path_factory.mktemp("perceptual")
    rows: dict[str, Distances] = {name: Distances() for name in VARIANTS}
    with ThreadPoolExecutor(4) as pool:
        per_seed = list(pool.map(lambda s: _seed_features(s, folder), SEEDS))
        unrelated = list(pool.map(compute_features, distinct_scenes(len(SEEDS), size=SIZE)))
        shuffled = list(pool.map(lambda s: compute_features(same_palette_shuffled(s, SIZE)), SEEDS))
        bursts = list(pool.map(lambda s: compute_features(similar_scene(s, size=SIZE)), SEEDS))
        horizons = list(
            pool.map(
                lambda s: (
                    compute_features(horizon_scene(s, 1, SIZE)),
                    compute_features(horizon_scene(s, 2, SIZE)),
                ),
                SEEDS,
            )
        )
        pages = list(pool.map(lambda s: compute_features(text_page(s, SIZE)), SEEDS))
    originals = {seed: original for seed, (original, _) in zip(SEEDS, per_seed, strict=True)}
    for original, variants in per_seed:
        for name, features in variants.items():
            rows[name].add(original, features)
    rows["UNRELATED"] = Distances()
    for i, a in enumerate(unrelated):
        for b in unrelated[i + 1 :]:
            rows["UNRELATED"].add(a, b)
    rows["neg:shuffled"] = Distances()
    rows["near:burst"] = Distances()
    for (original, _), other, burst in zip(per_seed, shuffled, bursts, strict=True):
        rows["neg:shuffled"].add(original, other)
        rows["near:burst"].add(original, burst)
    rows["?:horizon"] = Distances()
    for a, b in horizons:
        rows["?:horizon"].add(a, b)
    rows["?:text_pages"] = Distances()
    for a, b in pairwise(pages):
        rows["?:text_pages"].add(a, b)
    return Measured(originals, rows)


def _cell(values: list[int]) -> str:
    data = np.array(values)
    return f"{data.min():2d} {np.median(data):4.1f} {np.percentile(data, 95):4.1f} {data.max():2d}"


def test_print_distance_table(measured: Measured) -> None:
    """The table the near-duplicate matcher picks its thresholds from (run with -s)."""
    header = "".join(f"{name:>17}" for name in (*HASH_FEATURES, "colour"))
    lines = [f"{'pair':18}{header}", f"{'':18}" + "  min  med  p95 max" * 4 + "  min  med  max"]
    for name, row in measured.rows.items():
        cells = "".join(f"{_cell(row.bits[h]):>17}" for h in HASH_FEATURES)
        colour = np.array(row.colour)
        cells += f"  {colour.min():.2f} {np.median(colour):.2f} {colour.max():.2f}"
        lines.append(f"{name:18}{cells}")
    print("\n" + "\n".join(lines))
    assert len(measured.rows) == len(VARIANTS) + 5


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_variants_stay_close(measured: Measured, variant: str) -> None:
    row = measured.rows[variant]
    for name in HASH_FEATURES:
        bits = np.array(row.bits[name])
        assert np.percentile(bits, 95) <= 8, (variant, name, sorted(bits))
        assert bits.max() <= 12, (variant, name, sorted(bits))
    assert max(row.colour) <= 0.5, (variant, row.colour)


def test_unrelated_pictures_are_far_apart(measured: Measured) -> None:
    row = measured.rows["UNRELATED"]
    for name in HASH_FEATURES:
        bits = np.array(row.bits[name])
        floor = 14 if name == "ahash" else 20  # ahash is the weakest: the matcher should know
        assert np.percentile(bits, 5) >= floor, (name, np.percentile(bits, 5))
        assert np.median(bits) >= 26, name
    assert np.percentile(row.colour, 5) >= 0.8


def test_same_colours_in_another_layout_are_far_apart(measured: Measured) -> None:
    row = measured.rows["neg:shuffled"]
    for name in HASH_FEATURES:
        assert min(row.bits[name]) >= 16, (name, row.bits[name])
    assert min(row.colour) >= 1.0


def test_every_variant_beats_every_unrelated_pair_on_phash(measured: Measured) -> None:
    worst_variant = max(max(measured.rows[v].bits[FEATURE_PHASH]) for v in VARIANTS)
    best_unrelated = min(measured.rows["UNRELATED"].bits[FEATURE_PHASH])
    assert worst_variant < best_unrelated


# --------------------------------------------------------------------------- the features


def test_the_hasher_plugin_returns_every_feature() -> None:
    hasher = PerceptualHasher()
    assert (hasher.name, hasher.version, hasher.media_types) == (
        "perceptual",
        p.PERCEPTUAL_VERSION,
        frozenset({MediaType.IMAGE}),
    )
    features = hasher.compute(scene(1, (160, 120)))
    assert {name: len(value) for name, value in features.items()} == {
        "ahash": 8,
        "dhash": 8,
        "phash": 8,
        "whash": 8,
        "colour": 48,
        "pmeta": 25,
    }
    assert set(p.VERSIONS) == set(ALL_FEATURES) == set(features)


def test_same_pixels_give_the_same_bytes_in_any_thread(small_scene: Image.Image) -> None:
    first = compute_features(small_scene)
    assert compute_features(small_scene.copy()) == first
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(compute_features, [small_scene] * 3)) == [first] * 3


def test_known_values_pin_the_algorithm() -> None:
    """A left-to-right ramp: no dhash cell is brighter than its right neighbour, so all 0."""
    ramp = np.tile(np.linspace(0, 255, 256, dtype=np.float64), (256, 1)).astype(np.uint8)
    features = compute_features(Image.fromarray(ramp, "L"))
    assert features["dhash"] == bytes(8)
    # The left half of every row of 8x8 cells is below the mean.
    assert features["ahash"] == bytes([0b00001111]) * 8
    assert hamming(features["phash"], compute_features(Image.fromarray(ramp.T, "L"))["phash"]) > 20


def test_exif_rotated_copy_hashes_like_the_upright_one(tmp_path: Path) -> None:
    image = scene(5, SIZE)
    upright = load(to_bytes(image, "PNG"), tmp_path / "upright.png")
    rotated = VARIANTS["exif_rotated"](image)
    turned = load(rotated.data, tmp_path / "rotated.jpg")
    for name in HASH_FEATURES:
        assert hamming(upright[name], turned[name]) <= 4, name
    # Without the orientation applied, the stored pixels look nothing like it.
    stored = compute_features(Image.open(io.BytesIO(rotated.data)).convert("RGB"))
    assert hamming(upright[FEATURE_PHASH], stored[FEATURE_PHASH]) >= 16


# --------------------------------------------------------------------------- low detail


def _noisy_flat(level: int, noise: float, seed: int = 0) -> Image.Image:
    rng = np.random.default_rng(seed)
    data = level + rng.normal(0, noise, (SIZE[1], SIZE[0], 3))
    return Image.fromarray(np.clip(data, 0, 255).astype(np.uint8), "RGB")


def _faint_gradient() -> Image.Image:
    ramp = np.linspace(118, 124, SIZE[0])[None, :, None] * np.ones((SIZE[1], 1, 3))
    return Image.fromarray(np.rint(ramp).astype(np.uint8), "RGB")


@pytest.mark.parametrize(
    "make",
    [
        lambda: flat_image(),
        lambda: flat_image((250, 250, 250), SIZE),
        lambda: _noisy_flat(30, 6.0),
        lambda: _noisy_flat(200, 3.0, seed=1),
        _faint_gradient,
        lambda: Image.new("RGB", (1, 1), (90, 10, 10)),
    ],
    ids=["dark", "white", "noisy_dark", "noisy_light", "faint_gradient", "one_pixel"],
)
def test_pictures_without_structure_are_low_detail(make: Callable[[], Image.Image]) -> None:
    assert meta(compute_features(make())).low_detail


def test_scenes_and_documents_are_not_low_detail(measured: Measured) -> None:
    assert not any(meta(features).low_detail for features in measured.originals.values())
    assert min(meta(features).detail for features in measured.originals.values()) > 3 * (
        p.LOW_DETAIL_STD
    )
    assert not meta(compute_features(text_page(3, SIZE))).low_detail


def test_tiny_and_gray_pictures_are_fine() -> None:
    assert len(compute_features(Image.new("RGB", (3, 2), (1, 2, 3)))) == len(ALL_FEATURES)
    gray = ImageOps.grayscale(scene(2, (160, 120)))
    assert compute_features(gray) == compute_features(gray.convert("RGB"))
    with pytest.raises(ValueError, match="empty"):
        compute_features(Image.new("RGB", (0, 0)))


# --------------------------------------------------------------------------- borders


def test_screenshot_bars_are_trimmed(tmp_path: Path) -> None:
    image = scene(7, SIZE)
    original = compute_features(image)
    shot = VARIANTS["screenshot"](image)
    trimmed = load(shot.data, tmp_path / "shot.png")
    info = meta(trimmed)
    assert info.trimmed and not meta(original).trimmed
    assert info.box == pytest.approx((0.0, 1 / 6, 1.0, 5 / 6), abs=0.01)
    assert info.aspect == pytest.approx(SIZE[0] / SIZE[1], rel=0.02)
    for name in HASH_FEATURES:
        assert hamming(original[name], trimmed[name]) <= 4, name
    # The untrimmed picture's own hash is kept, and it is far from the photo's.
    assert hamming(info.full_phash, original[FEATURE_PHASH]) >= 10
    assert meta(original).full_phash == original[FEATURE_PHASH]


def _framed(top: tuple[int, int, int], bottom: tuple[int, int, int], bar: int) -> Image.Image:
    photo = scene(9, (240, 180))
    canvas = Image.new("RGB", (240, 180 + 2 * bar), top)
    canvas.paste(Image.new("RGB", (240, bar), bottom), (0, 180 + bar))
    canvas.paste(photo, (0, bar))
    return canvas


def test_each_side_has_its_own_bar_colour() -> None:
    info = meta(compute_features(_framed((255, 255, 255), SCREENSHOT_BAR, 40)))
    assert info.trimmed
    assert info.box == pytest.approx((0.0, 40 / 260, 1.0, 220 / 260), abs=0.005)


def test_bars_are_kept_when_too_little_would_be_left() -> None:
    photo = scene(9, (100, 60))
    canvas = Image.new("RGB", (400, 300), (0, 0, 0))
    canvas.paste(photo, (150, 120))  # 5% of the area
    assert not meta(compute_features(canvas)).trimmed


def test_a_single_dark_edge_line_is_not_a_bar() -> None:
    image = scene(4, SIZE)
    image.paste(Image.new("RGB", (SIZE[0], 1), (0, 0, 0)), (0, 0))
    assert not meta(compute_features(image)).trimmed


def test_jpeg_noise_on_a_bar_does_not_stop_the_trim(tmp_path: Path) -> None:
    framed = _framed(SCREENSHOT_BAR, SCREENSHOT_BAR, 50)
    info = meta(load(to_bytes(framed, "JPEG", quality=60), tmp_path / "framed.jpg"))
    assert info.trimmed
    assert info.box[1] == pytest.approx(50 / 280, abs=0.02)


# --------------------------------------------------------------------------- colour


def test_colour_distance_ignores_chroma_against_grayscale() -> None:
    image = scene(11, SIZE)
    colour = compute_features(image)[FEATURE_COLOUR]
    gray = compute_features(ImageOps.grayscale(image))[FEATURE_COLOUR]
    swapped = compute_features(Image.merge("RGB", image.split()[::-1]))[FEATURE_COLOUR]
    assert p.is_grayscale(gray) and not p.is_grayscale(colour)
    assert colour_distance(colour, gray) < 0.05
    assert colour_distance(colour, gray) == colour_distance(gray, colour)
    # Same layout, other colours: the chroma term tells them apart.
    assert colour_distance(colour, swapped) > colour_distance(colour, gray) + 0.2
    assert colour_distance(colour, colour) == 0.0


def test_colour_distance_of_flat_pictures_is_sane() -> None:
    dark = compute_features(flat_image())[FEATURE_COLOUR]
    light = compute_features(flat_image((200, 200, 200), SIZE))[FEATURE_COLOUR]
    assert colour_distance(dark, light) == pytest.approx(0.0)
    with pytest.raises(ValueError, match="48 bytes"):
        colour_distance(dark, dark[:-1])


# --------------------------------------------------------------------------- distances


def test_hamming_helpers_agree() -> None:
    rng = np.random.default_rng(3)
    hashes = [rng.bytes(8) for _ in range(50)]
    array = to_uint64_array(hashes)
    assert array.dtype == np.uint64 and int(array[0]) == int.from_bytes(hashes[0], "big")
    for query in hashes[:5]:
        expected = [hamming(query, other) for other in hashes]
        assert hamming_many(to_uint64(query), array).tolist() == expected
    assert hamming(b"\x00" * 8, b"\xff" * 8) == 64
    assert hamming(b"\x80" + bytes(7), bytes(8)) == 1
    with pytest.raises(ValueError):
        hamming(b"\x00", b"\x00\x00")
    with pytest.raises(ValueError):
        to_uint64(b"\x00")


def test_meta_round_trips() -> None:
    info = PerceptualMeta(True, False, (0.0, 0.25, 1.0, 0.75), 1.5, 12.5, b"\x01" * 8)
    again = PerceptualMeta.from_bytes(info.to_bytes())
    assert again.trimmed and not again.low_detail
    assert again.box == pytest.approx(info.box, abs=1e-4)
    assert (again.aspect, again.detail, again.full_phash) == (1.5, 12.5, b"\x01" * 8)
    with pytest.raises(ValueError, match="25 bytes"):
        PerceptualMeta.from_bytes(b"\x00" * 3)
