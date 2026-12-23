from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from mediasift.core.errors import JobCancelled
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
from mediasift.keeper import default_engine, image_rules
from mediasift.keeper.engine import Candidate
from mediasift.keeper.image_rules import (
    DETAIL_VERSIONS,
    FEATURE_DETAIL,
    FEATURE_EXPOSURE,
    FEATURE_SHARPNESS,
    QUALITY_VERSIONS,
    BytesPerPixelRule,
    ExposureRule,
    FormatRule,
    JpegQualityRule,
    LesserCopyRule,
    MetadataRule,
    ResolutionRule,
    SharpnessRule,
    decode,
    detail_shares,
    encode,
    ensure_quality_features,
    measure,
    measure_detail,
)
from mediasift.match.decisions import suggest_keepers
from mediasift.readers.image import PillowReader
from tests.keeper.helpers import cand
from tests.match.library import Library
from tests.media.images import (
    VARIANTS,
    EncodedImage,
    build_exif,
    photo,
    save_jpeg,
    scene,
    to_bytes,
)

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
    assert SharpnessRule().features == {FEATURE_SHARPNESS: 2}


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


def test_brightness_and_contrast_do_not_count_as_sharpness() -> None:
    picture = scene(1, SIZE)
    plain, _ = measure(picture)
    for enhance in (ImageEnhance.Brightness, ImageEnhance.Contrast):
        changed, _ = measure(enhance(picture).enhance(1.25))
        assert changed == pytest.approx(plain, rel=0.15)


def lesser(*candidates: Candidate) -> list[bool]:
    """Which files the lesser-copy rule puts below the others."""
    return [value == 0.0 for value in scores(LesserCopyRule(), *candidates)]


def shot(
    number: int,
    name: str = "",
    *,
    width: int = 4000,
    quality: int | None = 92,
    sharpness: float = 200.0,
    clipped: float = 0.0,
    facts: bool = True,
) -> Candidate:
    """A picture with what the measuring and the reader would say about it."""
    taken = datetime(2021, 6, 1) if facts else None
    camera = "Cam" if facts else None
    meta = jpeg_meta(
        width, width * 3 // 4, quality, taken_at=taken, camera_make=camera, has_exif=facts
    )
    features = {FEATURE_SHARPNESS: encode(sharpness), FEATURE_EXPOSURE: encode(clipped)}
    return cand(number, name, meta=meta, features=features)


@pytest.mark.parametrize(
    "copy",
    [
        shot(2, facts=False),
        shot(2, width=1600),
        shot(2, quality=70),
        shot(2, sharpness=40.0),
        shot(2, clipped=0.2),
        # A re-save writes what quality it likes: it does not make up for the lost facts.
        shot(2, quality=97, facts=False),
        # Nor does it make up for the lost pixels.
        shot(2, quality=97, width=1600),
        # More clipped, so it measures "sharper": that is not detail.
        shot(2, sharpness=600.0, clipped=0.3),
    ],
)
def test_a_copy_that_is_worse_and_nowhere_better_is_the_lesser(copy: Candidate) -> None:
    assert lesser(shot(1), copy) == [False, True]


@pytest.mark.parametrize(
    "other",
    [
        shot(2),
        # Within the noise of the measuring.
        shot(2, sharpness=230.0, quality=93, clipped=0.02),
        # Better in one thing, worse in another: more pixels but softer, or no facts but larger.
        shot(2, width=5000, sharpness=40.0),
        shot(2, width=5000, facts=False),
    ],
)
def test_the_rule_says_nothing_where_the_facts_do_not_settle_it(other: Candidate) -> None:
    assert lesser(shot(1), other) == [False, False]


@pytest.mark.parametrize(
    ("copy", "reason"),
    [
        pytest.param(
            shot(2, width=1600, quality=70, facts=False),
            "kept: higher resolution (4000×3000), more complete metadata (date, camera), "
            "less compressed (JPEG quality about 92)",
            id="resized",
        ),
        pytest.param(shot(2, sharpness=20.0), "kept: sharper", id="blurred"),
        pytest.param(
            shot(2, quality=70),
            "kept: less compressed (JPEG quality about 92)",
            id="recompressed",
        ),
        pytest.param(
            shot(2, facts=False), "kept: more complete metadata (date, camera)", id="stripped"
        ),
    ],
)
def test_the_reason_says_what_the_keeper_is_better_in(copy: Candidate, reason: str) -> None:
    choice = default_engine(MatchKind.SIMILAR_IMAGE).choose([copy, shot(1)])
    assert choice.keeper_id == 1
    assert choice.reason == reason


def test_beside_one_file_only_what_is_better_than_that_file_is_said() -> None:
    """The original has more pixels than the small copy, and not more than the blurred one."""
    engine = default_engine(MatchKind.SIMILAR_IMAGE)
    files = [shot(1), shot(2, width=1600), shot(3, sharpness=20.0)]
    best, *others = engine.rank(files)
    said = {o.file_id: engine.compare(best, o)[0] for o in others}
    assert {lead.name for lead in said.values()} == {"lesser_copy"}
    assert said[2].reason == "higher resolution (4000×3000)"
    assert said[3].reason == "sharper"
    assert engine.choose(files, against={2}).reason == "kept: higher resolution (4000×3000)"
    assert engine.choose(files, against={3}).reason == "kept: sharper"


def test_the_lesser_copy_reason_names_only_what_the_file_beats_others_in() -> None:
    files = [shot(1), shot(2, width=1600, facts=False), shot(3, sharpness=20.0)]
    reasons = [score.reason for score in LesserCopyRule().score_group(files)]
    both = "higher resolution (4000×3000), more complete metadata (date, camera)"
    assert reasons == [both, "", ""]
    raw = shot(4, "a.nef", quality=None)
    reasons = [score.reason for score in LesserCopyRule().score_group([raw, shot(5)])]
    assert reasons == ["NEF is more likely the original format", ""]


def test_frames_of_a_burst_are_told_apart_by_small_differences_in_sharpness() -> None:
    softer, sharpest = shot(1, sharpness=180.0), shot(2, sharpness=230.0)
    assert default_engine(MatchKind.BURST).choose([softer, sharpest]).keeper_id == 2


def test_a_raw_file_beats_its_jpeg_and_is_never_the_lesser() -> None:
    raw = shot(1, "a.nef", quality=None, sharpness=60.0)
    assert lesser(raw, shot(2, sharpness=60.0)) == [False, True]
    assert lesser(raw, shot(2, sharpness=600.0, width=5000)) == [False, False]


def test_a_file_that_was_not_measured_is_not_compared() -> None:
    unmeasured = cand(2, meta=jpeg_meta(100, 75))
    assert lesser(shot(1), unmeasured) == [False, False]


def test_the_original_in_downloads_is_kept_over_a_lesser_copy_in_pictures() -> None:
    original = shot(1, "Downloads/holiday.jpg")
    copy = shot(2, "Pictures/IMG_0001.jpg", width=1600, facts=False)
    choice = default_engine(MatchKind.SIMILAR_IMAGE).choose([copy, original])
    assert choice.keeper_id == original.id
    assert "higher resolution (4000×3000)" in choice.reason


# --- detail at full size ------------------------------------------------------------------

DETAIL_SIZE = (960, 720)
HOWS = Image.Resampling


def saved(picture: Image.Image, quality: int = 90) -> Image.Image:
    return EncodedImage(to_bytes(picture, "JPEG", quality=quality), ".jpg").image()


def enlarged(picture: Image.Image, share: float, how: HOWS = HOWS.BICUBIC) -> Image.Image:
    """Scaled down and up again to the size it had."""
    size = (round(picture.width * share), round(picture.height * share))
    return picture.resize(size, HOWS.LANCZOS).resize(picture.size, how)


def detailed(
    number: int, picture: Image.Image, codec: str = "JPEG", quality: int = 90, **more: object
) -> Candidate:
    """A candidate as the reader and all three measurements would describe it."""
    sharpness, clipped = measure(picture)
    meta = replace(jpeg_meta(*picture.size, quality, **more), codec=codec)
    features = {
        FEATURE_SHARPNESS: encode(sharpness),
        FEATURE_EXPOSURE: encode(clipped),
        FEATURE_DETAIL: measure_detail(picture),
    }
    return cand(number, meta=meta, features=features)


@pytest.fixture(scope="module")
def original() -> Image.Image:
    return saved(photo(4, "detailed", DETAIL_SIZE), 92)


@pytest.mark.parametrize("how", [HOWS.BICUBIC, HOWS.LANCZOS, HOWS.BILINEAR, HOWS.NEAREST])
@pytest.mark.parametrize("share", [0.35, 0.6])
def test_an_enlarged_copy_has_less_detail_than_its_pixels(
    original: Image.Image, share: float, how: HOWS
) -> None:
    copy = saved(enlarged(original, share, how), 95)
    for files, better in (([original, copy], 0), ([copy, original], 1)):
        shares = detail_shares([detailed(n, picture) for n, picture in enumerate(files)])
        assert shares[better] == 1.0
        assert shares[1 - better] < 0.8


def test_the_original_beats_an_enlarged_copy_in_a_better_place(original: Image.Image) -> None:
    """The copy claims a higher quality, is sharpened and lies among the pictures."""
    copy = enlarged(original, 0.45).filter(ImageFilter.UnsharpMask(2, 120, 2))
    first, second = detailed(1, saved(copy, 97), quality=97), detailed(2, original)
    first = replace(first, record=cand(1, "Pictures/IMG_0001.jpg").record)
    second = replace(second, record=cand(2, "Downloads/photo (1).jpg").record)
    choice = default_engine(MatchKind.SIMILAR_IMAGE).choose([first, second])
    assert choice.keeper_id == 2
    assert choice.reason == "kept: more real detail at the same size"


def test_detail_is_only_compared_where_it_can_say_something(original: Image.Image) -> None:
    copy = saved(enlarged(original, 0.4), 95)
    lacking = detailed(1, copy)
    assert detail_shares([lacking, detailed(2, original)]) == [0.375, 1.0]
    # Alone, beside a file that was not measured, or beside a picture of another size.
    assert detail_shares([lacking]) == [1.0]
    assert detail_shares([lacking, cand(2, meta=jpeg_meta(*DETAIL_SIZE))]) == [1.0, 1.0]
    larger = detailed(2, original.resize((1200, 900), HOWS.LANCZOS))
    assert detail_shares([lacking, larger]) == [1.0, 1.0]
    # WebP leaves marks of its own, which are no detail.
    assert detail_shares([lacking, detailed(2, original, codec="WEBP")]) == [1.0, 1.0]
    # A file with the camera's facts is not made from one without them.
    with_facts = detailed(1, copy, camera_make="Cam", taken_at=datetime(2021, 6, 1))
    assert detail_shares([with_facts, detailed(2, original)]) == [1.0, 1.0]


def test_the_shares_of_a_group_are_those_of_its_pairs(original: Image.Image) -> None:
    """A group is judged in one go: each picture gets the least that any other one shows."""
    files = [
        detailed(1, original),
        detailed(2, saved(enlarged(original, 0.35), 95)),
        detailed(3, saved(enlarged(original, 0.6, HOWS.NEAREST), 95)),
        detailed(4, saved(enlarged(original, 0.6), 95), codec="WEBP"),
        cand(5, meta=jpeg_meta(*DETAIL_SIZE)),
        detailed(6, original.resize((1200, 900), HOWS.LANCZOS)),
        detailed(7, saved(original, 60)),
    ]
    beside = [
        min(detail_shares([one, other])[0] for other in files if other is not one) for one in files
    ]
    assert detail_shares(files) == beside
    assert len(set(beside)) > 2


def test_words_written_over_a_soft_picture_are_not_its_detail() -> None:
    soft = photo(3, "detailed", DETAIL_SIZE).filter(ImageFilter.GaussianBlur(2))
    captioned = soft.copy()
    words = "Good morning to all\nfriends and family"
    ImageDraw.Draw(captioned).text((40, 440), words, fill="white", font_size=90)
    files = [detailed(1, saved(soft)), detailed(2, saved(captioned))]
    assert detail_shares(files) == [1.0, 1.0]


def test_an_enlarged_picture_counts_for_the_pixels_it_was_made_from(original: Image.Image) -> None:
    small = original.resize((576, 432), HOWS.LANCZOS)
    files = [detailed(1, saved(enlarged(original, 0.35), 95)), detailed(2, original)]
    files.append(detailed(3, saved(small)))
    found = ResolutionRule().score_group(files)
    assert found[1].value > found[2].value > found[0].value
    assert [bool(score.reason) for score in found] == [False, True, True]


def test_a_picture_too_small_or_not_measured_has_no_detail_value() -> None:
    assert measure_detail(Image.new("RGB", (63, 500))) == b""
    assert len(measure_detail(Image.new("RGB", (64, 64)))) == 8 * 8 * 7 + 4


def test_bursts_do_not_compare_detail() -> None:
    assert FEATURE_DETAIL in default_engine(MatchKind.SIMILAR_IMAGE).features
    assert FEATURE_DETAIL not in default_engine(MatchKind.BURST).features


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


# --- which pictures are measured at full size ---------------------------------------------


class Watched(PillowReader):
    """Notes how large each picture was asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[tuple[str, int]] = []

    def load_image(self, path: Path, max_side: int) -> Image.Image:
        self.asked.append((path.name, max_side))
        return super().load_image(path, max_side)

    def full_size(self) -> list[str]:
        return sorted(name for name, side in self.asked if side > 512)


def similar_group(db: Database, folder: Path) -> dict[str, int]:
    """Two pictures of one size, a smaller one, and one in no group; ids by name."""
    lib = Library(db)
    root = lib.add_root(folder)
    picture = photo(5, "detailed", (640, 480))
    pictures = {
        "a.jpg": picture,
        "b.jpg": enlarged(picture, 0.4),
        "small.jpg": picture.resize((320, 240)),
        "other.jpg": picture,
    }
    for name, image in pictures.items():
        save_jpeg(image, root.path / name, 90)
    ids = {name: record.id for name, record in lib.index(root).items()}
    reader = PillowReader()
    stats = {name: (root.path / name).stat() for name in ids}
    MetadataRepo(db).put_many(
        MetadataValue(
            ids[name],
            reader.name,
            reader.version,
            reader.read_metadata(root.path / name),
            stats[name].st_size,
            stats[name].st_mtime_ns,
        )
        for name in ids
    )
    members = tuple(MatchMember(i) for name, i in sorted(ids.items()) if name != "other.jpg")
    group = MatchGroup(MatchKind.SIMILAR_IMAGE, members)
    MatchesRepo(db).replace_run(MatchKind.SIMILAR_IMAGE, [group], matcher="t", matcher_version=1)
    return ids


def stored_detail(db: Database, ids: dict[str, int]) -> set[int]:
    version = DETAIL_VERSIONS[FEATURE_DETAIL]
    return set(FeaturesRepo(db).get_many(ids.values(), FEATURE_DETAIL, version))


def test_only_pictures_of_one_size_are_read_in_full_and_once(tmp_path: Path, db: Database) -> None:
    ids = similar_group(db, tmp_path / "photos")
    reader = Watched()
    ensure_quality_features(db, JobContext(), ids.values(), lambda path: reader)
    assert reader.full_size() == ["a.jpg", "b.jpg"]
    assert stored_detail(db, ids) == {ids["a.jpg"], ids["b.jpg"]}
    reader.asked.clear()
    ensure_quality_features(db, JobContext(), ids.values(), lambda path: reader)
    assert reader.asked == []


def test_part_of_a_group_is_not_read_in_full(tmp_path: Path, db: Database) -> None:
    """As for the frames of a burst that also lie in a group of similar pictures."""
    ids = similar_group(db, tmp_path / "photos")
    reader = Watched()
    frames = [ids["a.jpg"], ids["b.jpg"]]
    ensure_quality_features(db, JobContext(), frames, lambda path: reader)
    assert reader.full_size() == []


def test_very_large_pictures_are_not_read_in_full(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(image_rules, "MAX_DETAIL_PIXELS", 640 * 480 - 1)
    ids = similar_group(db, tmp_path / "photos")
    reader = Watched()
    ensure_quality_features(db, JobContext(), ids.values(), lambda path: reader)
    assert reader.full_size() == []


def test_a_cancelled_run_leaves_only_whole_values(tmp_path: Path, db: Database) -> None:
    ids = similar_group(db, tmp_path / "photos")
    job = JobContext()

    class Cancelling(Watched):
        def load_image(self, path: Path, max_side: int) -> Image.Image:
            if max_side > 512:
                job.cancel.cancel()
            return super().load_image(path, max_side)

    reader = Cancelling()
    with pytest.raises(JobCancelled):
        ensure_quality_features(db, job, ids.values(), lambda path: reader, workers=1)
    assert len(stored_detail(db, ids)) == 1
    ensure_quality_features(db, JobContext(), ids.values(), lambda path: PillowReader())
    assert len(stored_detail(db, ids)) == 2


def test_only_so_many_pixels_are_decoded_at_once() -> None:
    budget = image_rules._PixelBudget(100)
    lock = threading.Lock()
    now: list[int] = []
    most: list[int] = []

    def work(pixels: int) -> None:
        with budget.take(pixels):
            with lock:
                now.append(min(pixels, 100))
                most.append(sum(now))
            time.sleep(0.002)
            with lock:
                now.remove(min(pixels, 100))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, [40, 50, 60, 500, 10] * 8))
    assert max(most) <= 100 and len(most) == 40
