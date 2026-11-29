from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image, ImageFilter

from mediasift.core.types import (
    Choice,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    MediaType,
)
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.matches import MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.jobs.context import JobContext
from mediasift.keeper import default_engine
from mediasift.keeper.engine import Candidate
from mediasift.keeper.image_rules import (
    FEATURE_EXPOSURE,
    FEATURE_SHARPNESS,
    QUALITY_VERSIONS,
    BytesPerPixelRule,
    ExposureRule,
    FormatRule,
    JpegQualityRule,
    MetadataRule,
    ResolutionRule,
    SharpnessRule,
    decode,
    encode,
    ensure_quality_features,
    measure,
)
from mediasift.match.decisions import suggest_keepers
from mediasift.readers.image import PillowReader
from tests.keeper.helpers import cand
from tests.match.library import Library
from tests.media.images import VARIANTS, build_exif, save_jpeg, scene

SIZE = (480, 360)
PLANTED_VARIANTS = ("resize_50", "whatsapp", "recompress_q40", "slight_blur")


def jpeg_meta(width: int, height: int, quality: int | None = 90, **more: object) -> MediaMetadata:
    extra: dict[str, object] = {"has_exif": bool(more.pop("has_exif", False))}
    if quality is not None:
        extra["jpeg_quality_estimate"] = quality
    return MediaMetadata(width=width, height=height, codec="JPEG", extra=extra, **more)  # type: ignore[arg-type]


def scores(rule: object, *candidates: Candidate) -> list[float]:
    return [s.value for s in rule.score_group(list(candidates))]  # type: ignore[attr-defined]


# --- measuring --------------------------------------------------------------------------


def test_blur_lowers_sharpness_and_flat_white_is_all_clipped() -> None:
    picture = scene(1, SIZE)
    sharp, clipped = measure(picture)
    blurred, _ = measure(picture.filter(ImageFilter.GaussianBlur(1.2)))
    assert sharp > blurred * 1.5
    assert clipped < 0.05
    assert measure(Image.new("RGB", (64, 48), (255, 255, 255))) == (0.0, 1.0)


def test_a_small_copy_measures_softer_than_the_original() -> None:
    picture = scene(2, SIZE)
    half = picture.resize((240, 180), Image.Resampling.LANCZOS)
    assert measure(picture)[0] > measure(half)[0]


def test_feature_values_round_trip() -> None:
    assert decode(encode(12.5)) == 12.5
    assert decode(None) is None
    assert decode(b"short") is None
    assert decode(encode(float("inf"))) is None


# --- each rule --------------------------------------------------------------------------


def test_resolution() -> None:
    big, small, unknown = (
        cand(1, meta=jpeg_meta(480, 360)),
        cand(2, meta=jpeg_meta(240, 180)),
        cand(3),
    )
    values = scores(ResolutionRule(), big, small, unknown)
    assert values[0] > values[1]
    assert values[2] == pytest.approx((values[0] + values[1]) / 2)  # unknown is neutral
    assert ResolutionRule().score_group([big])[0].reason == "higher resolution (480×360)"
    # A few pixels cropped away do not count.
    assert scores(ResolutionRule(), big, cand(4, meta=jpeg_meta(478, 358)))[0] == pytest.approx(
        scores(ResolutionRule(), cand(4, meta=jpeg_meta(478, 358)))[0]
    )


def test_jpeg_quality_only_compares_jpegs() -> None:
    q90, q40 = cand(1, meta=jpeg_meta(10, 10, 90)), cand(2, meta=jpeg_meta(10, 10, 40))
    png = cand(3, "a.png", meta=MediaMetadata(width=10, height=10, codec="PNG"))
    assert scores(JpegQualityRule(), q90, q40, png) == [90.0, 40.0, 65.0]
    assert (
        JpegQualityRule().score_group([q90])[0].reason == "less compressed (JPEG quality about 90)"
    )


def test_bytes_per_pixel() -> None:
    rich = cand(1, meta=jpeg_meta(100, 100), size=20_000)
    poor = cand(2, meta=jpeg_meta(100, 100), size=5_000)
    first, second = scores(BytesPerPixelRule(), rich, poor)
    assert first > second


def test_sharpness_and_exposure_read_the_cached_features() -> None:
    crisp = cand(1, features={FEATURE_SHARPNESS: encode(400.0), FEATURE_EXPOSURE: encode(0.0)})
    soft = cand(2, features={FEATURE_SHARPNESS: encode(40.0), FEATURE_EXPOSURE: encode(0.2)})
    unknown = cand(3)
    sharp = scores(SharpnessRule(), crisp, soft, unknown)
    assert sharp[0] > sharp[2] > sharp[1]
    exposure = scores(ExposureRule(), crisp, soft, unknown)
    assert exposure[0] > exposure[2] > exposure[1]
    assert SharpnessRule().features == {FEATURE_SHARPNESS: 1}


def test_metadata_completeness() -> None:
    full = cand(
        1,
        meta=jpeg_meta(
            10,
            10,
            taken_at=datetime(2021, 1, 1),
            camera_make="Make",
            gps_lat=1.0,
            gps_lon=2.0,
            has_exif=True,
        ),
    )
    bare = cand(2, meta=jpeg_meta(10, 10))
    assert scores(MetadataRule(), full, bare) == [4.0, 0.0]
    assert MetadataRule().score_group([full])[0].reason == (
        "more complete metadata (date, camera, location)"
    )


def test_format_is_a_weak_hint() -> None:
    files = [
        cand(1, "a.dng"),
        cand(2, "a.heic"),
        cand(3, "a.png"),
        cand(4, "a.jpg"),
        cand(5, "a.webp"),
    ]
    assert scores(FormatRule(), *files) == [2.0, 1.0, 1.0, 0.0, 0.0]


def test_picture_rules_do_not_tell_other_media_apart() -> None:
    songs = [cand(1, "a.mp3", media=MediaType.AUDIO), cand(2, "b.flac", media=MediaType.AUDIO)]
    for rule in (ResolutionRule(), MetadataRule(), FormatRule(), JpegQualityRule()):
        first, second = scores(rule, *songs)
        assert first == second


# --- the planted original wins ------------------------------------------------------------


def plant(folder: Path, seed: int) -> dict[str, Path]:
    """An original (full size, quality 90, EXIF) and its variants, with one modified time."""
    picture = scene(seed, SIZE)
    exif = build_exif(taken=datetime(2021, 6, 1, 12, 0), make="Cam", model="One", gps=(30.0, 31.0))
    files = {"original": save_jpeg(picture, folder / f"s{seed}" / "original.jpg", 90, exif)}
    for name in PLANTED_VARIANTS:
        encoded = VARIANTS[name](picture)
        path = folder / f"s{seed}" / f"{name}{encoded.ext}"
        path.write_bytes(encoded.data)
        files[name] = path
    for path in files.values():
        os.utime(path, ns=(1_600_000_000 * 10**9, 1_600_000_000 * 10**9))
    return files


def candidates_of(files: dict[str, Path]) -> dict[str, Candidate]:
    reader = PillowReader()
    found = {}
    for n, (name, path) in enumerate(files.items(), start=1):
        sharpness, exposure = measure(reader.load_image(path, 512))
        found[name] = cand(
            n,
            path.name,
            meta=reader.read_metadata(path),
            size=path.stat().st_size,
            features={FEATURE_SHARPNESS: encode(sharpness), FEATURE_EXPOSURE: encode(exposure)},
        )
    return found


def test_the_original_wins_over_its_variants(tmp_path: Path) -> None:
    engine = default_engine(MatchKind.SIMILAR_IMAGE)
    wins = 0
    for seed in range(20):
        found = candidates_of(plant(tmp_path, seed))
        # The original is not the first indexed: a tie would not make it win.
        ordered = [found[name] for name in PLANTED_VARIANTS] + [found["original"]]
        wins += engine.choose(ordered).keeper_id == found["original"].id
    assert wins >= 19


def test_the_reason_names_what_makes_the_original_better(tmp_path: Path) -> None:
    found = candidates_of(plant(tmp_path, 7))
    choice = default_engine(MatchKind.SIMILAR_IMAGE).choose(list(found.values()))
    assert choice.keeper_id == found["original"].id
    assert choice.reason.startswith("kept: ")
    assert 1 <= len(choice.reasons) <= 3


# --- with a library -----------------------------------------------------------------------


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database.open(tmp_path / "library") as database:
        yield database


def test_quality_features_are_computed_once_and_used(tmp_path: Path, db: Database) -> None:
    lib = Library(db)
    root = lib.add_root(tmp_path / "photos")
    plant(root.path, 3)
    (root.path / "notes.mp3").write_bytes(b"not a picture")
    records = lib.index(root)
    ids = [record.id for record in records.values()]

    first = ensure_quality_features(db, JobContext(), ids)
    assert first.computed == 5 and first.issue_count == 0
    assert ensure_quality_features(db, JobContext(), ids).computed == 0
    stored = FeaturesRepo(db).get_many(ids, FEATURE_SHARPNESS, QUALITY_VERSIONS[FEATURE_SHARPNESS])
    assert len(stored) == 5

    reader = PillowReader()
    MetadataRepo(db).put_many(
        MetadataValue(
            r.id,
            reader.name,
            reader.version,
            reader.read_metadata(r.path),
            r.signature.size,
            r.signature.mtime_ns,
        )
        for r in records.values()
        if r.media_type is MediaType.IMAGE
    )
    pictures = sorted(
        (r for r in records.values() if r.media_type is MediaType.IMAGE), key=lambda r: r.id
    )
    group = MatchGroup(MatchKind.SIMILAR_IMAGE, tuple(MatchMember(r.id) for r in pictures))
    MatchesRepo(db).replace_run(MatchKind.SIMILAR_IMAGE, [group], matcher="test", matcher_version=1)

    summary = suggest_keepers(
        db, MatchKind.SIMILAR_IMAGE, JobContext(), engine=default_engine(MatchKind.SIMILAR_IMAGE)
    )
    assert (summary.keep, summary.remove) == (1, 4)
    stored_group = next(MatchesRepo(db).iter_groups(MatchKind.SIMILAR_IMAGE))
    decisions = MatchesRepo(db).decisions(stored_group.id)
    keeper = records["s3/original.jpg"].id
    assert decisions[keeper].choice is Choice.KEEP
    assert all(d.reason == "duplicate of original.jpg" for f, d in decisions.items() if f != keeper)


def test_an_unreadable_picture_is_an_issue_not_a_crash(tmp_path: Path, db: Database) -> None:
    lib = Library(db)
    root = lib.add_root(tmp_path / "photos")
    (root.path / "broken.jpg").write_bytes(b"\xff\xd8 not really")
    records = lib.index(root)
    summary = ensure_quality_features(db, JobContext(), [r.id for r in records.values()])
    assert summary.computed == 0
    assert summary.issue_count == 1
