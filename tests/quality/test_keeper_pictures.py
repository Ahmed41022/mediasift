"""Does the planted best picture win? Measured on generated groups (docs/PLAN.md, phase 8).

Each group holds one original and worse copies of it, under names, folders and dates drawn at
random, often against the original. The files set is made of real pictures, read by the real
readers; the other sets are made of metadata and features only, so there can be many of them.

Left out of the score, because the facts do not settle them:

- a camera's raw file against the JPEG it wrote beside it (either counts);
- a copy enlarged beyond the original's size against that original: a soft original beside a
  small copy of it looks the same (measured: the detail breaks off beyond the small one's by up
  to 24 dB in honest soft originals, more than in nearly every enlargement);
- a brighter or darker copy that loses no highlights or shadows: that is an edit;
- a WebP re-encode of an original without any camera facts (a download, a scan): nothing in
  the facts tells which of the two is the re-encode. The other faults are measured for such
  originals in a set of their own.

What such originals lose now and then is a copy that no fact tells from them: the same picture
saved once more at the same quality, or an enlarged copy of a picture without fine detail.
"""

from __future__ import annotations

import json
import os
import random
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from pathlib import Path

import pytest
from PIL import Image, ImageEnhance

from mediasift.core.types import (
    Choice,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
)
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.jobs.context import JobContext
from mediasift.keeper import default_engine
from mediasift.keeper.engine import Candidate, KeeperEngine
from mediasift.keeper.image_rules import (
    FEATURE_DETAIL,
    FEATURE_EXPOSURE,
    FEATURE_SHARPNESS,
    detail_shares,
    encode,
    ensure_quality_features,
    measure_detail,
)
from mediasift.match.decisions import suggest_keepers
from mediasift.readers.image import PillowReader
from tests.keeper.helpers import cand
from tests.match.library import Library
from tests.media.images import (
    FAULTS,
    PHOTO_KINDS,
    SOFT_KINDS,
    EncodedImage,
    build_exif,
    photo,
    soft_photo,
    to_bytes,
    worse_copy,
)

FLOORS = json.loads(
    (Path(__file__).parent / "floors_keeper_pictures.json").read_text(encoding="utf-8")
)
SIZE = (1280, 960)
FILE_GROUPS = 64

GOOD_FOLDERS = ("DCIM/Camera", "Pictures", "Pictures/Trip")
OTHER_FOLDERS = ("Desktop", "stuff", "backup/old/photos")
COPY_FOLDERS = ("Downloads", "WhatsApp Images", "Telegram", "Download/saved")
FOLDERS = GOOD_FOLDERS + OTHER_FOLDERS + COPY_FOLDERS
CAMERA_NAMES = ("IMG_{n:04}", "PXL_20210601_12{n:04}", "DSC{n:05}")
PLAIN_NAMES = ("holiday {n}", "photo{n}", "IMG-20210601-WA{n:04}", "Screenshot_{n}")
COPY_NAMES = ("IMG_{n:04} (1)", "holiday {n} - Copy", "copy (1) {n}")
NAMES = CAMERA_NAMES + PLAIN_NAMES + COPY_NAMES


def same_pixels(one: Path, other: Path) -> bool:
    """A copy that decodes to the same pixels is as good as the original: it is no loss."""
    with Image.open(one) as first, Image.open(other) as second:
        return first.size == second.size and first.tobytes() == second.tobytes()


def check(name: str, lost: Sequence[str], total: int) -> None:
    """Fail with every lost group named when the share of wins is below the set's floor."""
    share = 1 - len(lost) / total
    print(f"{name}: {total - len(lost)}/{total} = {share:.4f}")
    assert share >= FLOORS[name], f"{name}: {share:.4f} of {total}; lost:\n" + "\n".join(lost)


# --- real files -------------------------------------------------------------------------


@dataclass(frozen=True)
class Planted:
    """One group on disk: its files by relative path, each with what was done to it."""

    title: str
    files: dict[str, str]

    @property
    def best(self) -> str:
        return next(rel for rel, what in self.files.items() if what == "original")


def mtime_ns(rng: random.Random) -> int:
    return rng.randrange(1_550_000_000, 1_700_000_000) * 10**9


def make_copy(
    original: Image.Image,
    first: str,
    faults: Sequence[str],
    rng: random.Random,
    quality: int,
    exif: Image.Exif | None,
) -> tuple[str, EncodedImage]:
    """A copy with one fault, and now and then a second one on top."""
    copy = worse_copy(original, first, rng, quality=quality, exif=exif)
    if rng.random() >= 0.35:
        return first, copy
    second = rng.choice(faults)
    image = copy.image()
    kept = image.getexif() if image.info.get("exif") else None
    again = worse_copy(image, second, rng, quality=quality, exif=kept)
    return f"{first}+{second}", again


@cache
def scenery(number: int) -> tuple[str, Image.Image]:
    """The kind and the picture of a group: the same with and without camera facts."""
    kind = PHOTO_KINDS[number % len(PHOTO_KINDS)]
    return kind, photo(number, kind, SIZE)


def plant(root: Path, number: int, *, camera: bool = True) -> Planted:
    """A group on disk. Without ``camera`` the original has no camera facts, and no copy is a
    WebP re-encode: nothing in the facts tells one from a JPEG."""
    faults = FAULTS if camera else tuple(fault for fault in FAULTS if fault != "webp")
    rng = random.Random(number)
    kind, picture = scenery(number)
    quality = rng.randint(88, 95)
    gps = (30.0, 31.0) if rng.random() < 0.7 else None
    exif = None
    if camera:
        exif = build_exif(taken=datetime(2021, 6, 1, 12), make="Cam", model="One", gps=gps)
    params = {} if exif is None else {"exif": exif}
    original = EncodedImage(to_bytes(picture, "JPEG", quality=quality, **params), ".jpg")
    # Every fault leads in turn, so that each is met in many groups.
    leading = [faults[number % len(faults)]]
    leading += rng.choices(faults, k=rng.randint(0, 3))
    made = [("original", original)]
    made += [make_copy(picture, fault, faults, rng, quality, exif) for fault in leading]
    files: dict[str, str] = {}
    for what, encoded in made:
        name = rng.choice(NAMES).format(n=rng.randrange(10_000))
        rel = f"g{number:03}/{rng.choice(FOLDERS)}/{name}{encoded.ext}"
        while rel in files:
            rel = rel.replace(encoded.ext, f"_{len(files)}{encoded.ext}")
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded.data)
        stamp = mtime_ns(rng)
        os.utime(path, ns=(stamp, stamp))
        files[rel] = what
    return Planted(f"g{number:03} {kind} q{quality}", files)


def suggested(db: Database, lib: Library, root_path: Path, groups: list[Planted]) -> list[str]:
    """Index, read, group, measure and suggest; the kept file of each group, in order."""
    root = lib.add_root(root_path)
    records = lib.index(root)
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
    )
    stored = [
        MatchGroup(
            MatchKind.SIMILAR_IMAGE,
            tuple(MatchMember(i) for i in sorted(records[rel].id for rel in group.files)),
        )
        for group in groups
    ]
    matches = MatchesRepo(db)
    matches.replace_run(MatchKind.SIMILAR_IMAGE, stored, matcher="test", matcher_version=1)
    ids = [r.id for r in records.values()]
    assert ensure_quality_features(db, JobContext(), ids, workers=8).issue_count == 0
    engine = default_engine(MatchKind.SIMILAR_IMAGE)
    suggest_keepers(db, MatchKind.SIMILAR_IMAGE, JobContext(), engine=engine)
    names = {record.id: rel for rel, record in records.items()}
    kept: dict[str, str] = {}
    for group in matches.iter_groups(MatchKind.SIMILAR_IMAGE):
        for file_id, decision in matches.decisions(group.id).items():
            if decision.choice is Choice.KEEP:
                rel = names[file_id]
                kept[rel.split("/")[0]] = rel
    return [kept[group.best.split("/")[0]] for group in groups]


@pytest.mark.parametrize(
    ("name", "camera"), [("files", True), ("no_camera_facts", False)], ids=["camera", "bare"]
)
def test_the_original_is_kept_among_real_files(tmp_path: Path, name: str, camera: bool) -> None:
    root = tmp_path / "library"
    with ThreadPoolExecutor(8) as pool:
        numbers = range(FILE_GROUPS)
        groups = list(pool.map(lambda n: plant(root, n, camera=camera), numbers))
    with Database.open(tmp_path / "db") as db:
        kept = suggested(db, Library(db), root, groups)
    lost = [
        f"{g.title}: kept {g.files[rel]} ({rel}) over the original ({g.best})"
        for g, rel in zip(groups, kept, strict=True)
        if rel != g.best and not same_pixels(root / rel, root / g.best)
    ]
    check(name, lost, len(groups))


# --- honest originals with little detail ---------------------------------------------------

SOFT_ORIGINALS = 210
SOFT_SIZE = (480, 360)


def honest_copies(original: Image.Image, rng: random.Random) -> dict[str, Image.Image]:
    """What people and apps make of a picture at its own size, and enlarged copies of it."""
    pressed = _saved(original, 45)
    small = original.resize((216, 162), Image.Resampling.LANCZOS)
    smoothing = rng.choice([Image.Resampling.BICUBIC, Image.Resampling.LANCZOS])
    return {
        "pressed, saved again": _saved(pressed, 93),
        "brighter": _saved(ImageEnhance.Brightness(original).enhance(1.25), 92),
        "enlarged": _saved(small.resize(original.size, smoothing), rng.randint(80, 97)),
    }


def _saved(picture: Image.Image, quality: int) -> Image.Image:
    return EncodedImage(to_bytes(picture, "JPEG", quality=quality), ".jpg").image()


def measured(number: int, picture: Image.Image) -> Candidate:
    meta = MediaMetadata(width=picture.width, height=picture.height, codec="JPEG")
    return cand(number, meta=meta, features={FEATURE_DETAIL: measure_detail(picture)})


def called_enlarged(number: int) -> list[str]:
    """The copies beside which this honest original seems to lack detail."""
    rng = random.Random(number)
    kind = SOFT_KINDS[number % len(SOFT_KINDS)]
    original = _saved(soft_photo(number, kind, SOFT_SIZE), rng.randint(75, 96))
    first = measured(1, original)
    return [
        f"{number} {kind}: {what}"
        for what, copy in honest_copies(original, rng).items()
        if detail_shares([first, measured(2, copy)])[0] < 1
    ]


def test_no_soft_dark_smooth_or_noisy_original_is_called_enlarged() -> None:
    with ThreadPoolExecutor(8) as pool:
        wrong = [
            line for found in pool.map(called_enlarged, range(SOFT_ORIGINALS)) for line in found
        ]
    assert not wrong, "\n".join(wrong)


# --- made-up facts: many groups, no pictures ----------------------------------------------

SYNTHETIC_GROUPS = 400
# Longer side and shorter side of phone sensors: 12, 24, 48 and 50 MP.
PHONE_SIZES = ((4000, 3000), (5712, 4284), (8000, 6000), (8160, 6120))
CAMERA_SIZES = ((6000, 4000), (6240, 4160), (8256, 5504))
RAW_SUFFIXES = (".arw", ".nef", ".cr3", ".dng")
# How a copy's sharpness measures against its original's, as seen on the real files above.
SHARPNESS = {
    "chat": (0.95, 1.2),
    "recompressed": (0.8, 1.1),
    "enlarged": (0.4, 1.0),
    "blurred": (0.08, 0.4),
    "overexposed": (0.8, 1.4),
    "underexposed": (0.8, 1.4),
    "stripped": (0.97, 1.02),
    "screenshot": (0.95, 1.15),
    "webp": (0.7, 1.03),
}


@dataclass(frozen=True)
class Picture:
    """What a reader and the measuring would say about one file."""

    width: int
    height: int
    quality: int | None
    sharpness: float
    clipped: float
    size: int
    taken: datetime | None
    camera: str | None = None
    gps: tuple[float, float] | None = None
    codec: str | None = "JPEG"
    suffix: str = ".jpg"


def candidate(number: int, picture: Picture, rel: str, stamp: int) -> Candidate:
    extra: dict[str, object] = {"has_exif": picture.taken is not None}
    if picture.quality is not None:
        extra["jpeg_quality_estimate"] = picture.quality
    lat, lon = picture.gps or (None, None)
    meta = MediaMetadata(
        width=picture.width,
        height=picture.height,
        codec=picture.codec,
        taken_at=picture.taken,
        camera_make=picture.camera,
        gps_lat=lat,
        gps_lon=lon,
        extra=extra,
    )
    features = {
        FEATURE_SHARPNESS: encode(picture.sharpness),
        FEATURE_EXPOSURE: encode(picture.clipped),
    }
    return cand(number, rel, meta=meta, size=picture.size, mtime_ns=stamp, features=features)


def original_picture(rng: random.Random, size: tuple[int, int]) -> Picture:
    quality = rng.randint(90, 97)
    pixels = size[0] * size[1]
    return Picture(
        *size,
        quality=quality,
        sharpness=20 * 30 ** rng.random(),
        clipped=rng.uniform(0.0, 0.03),
        size=round(pixels * rng.uniform(0.25, 0.45)),
        taken=datetime(2021, 6, 1, 12),
        camera="Cam",
        gps=(30.0, 31.0) if rng.random() < 0.7 else None,
    )


def lesser_picture(original: Picture, fault: str, rng: random.Random) -> Picture:
    """What the facts of a copy with this fault look like."""
    sharpness = original.sharpness * rng.uniform(*SHARPNESS[fault])
    bare = replace(original, taken=None, camera=None, gps=None, sharpness=sharpness)
    kept = replace(original, sharpness=sharpness) if rng.random() < 0.5 else bare
    quality = original.quality or 95
    same = quality - rng.choice((0, 0, 3, 8))
    width, height, size = original.width, original.height, original.size
    if fault == "chat":
        scale = 1600 / width
        w, h = 1600, round(height * scale)
        return replace(
            bare, width=w, height=h, quality=rng.randint(65, 80), size=round(w * h * 0.15)
        )
    if fault == "recompressed":
        lower = rng.randint(50, quality - 10)
        return replace(kept, quality=lower, size=round(size * lower / quality * 0.7))
    if fault == "enlarged":
        return replace(bare, quality=rng.randint(88, 97), size=round(size * 0.6))
    if fault == "blurred":
        return replace(kept, quality=same, size=round(size * 0.6))
    if fault in ("overexposed", "underexposed"):
        clipped = original.clipped + rng.uniform(0.1, 0.3)
        return replace(kept, quality=same, clipped=clipped, size=round(size * 0.8))
    if fault == "stripped":
        return replace(bare, quality=same, size=size - 40_000 if same == quality else size // 2)
    if fault == "screenshot":
        w, h = 2000, round(height * 2000 / width)
        png = replace(bare, width=w, height=h, quality=None, codec="PNG", suffix=".png")
        return replace(png, size=w * h * 2)
    assert fault == "webp"
    return replace(
        bare, width=width, quality=None, codec="WEBP", suffix=".webp", size=round(size * 0.35)
    )


def random_place(rng: random.Random, taken: set[str], suffix: str) -> str:
    while True:
        name = rng.choice(NAMES).format(n=rng.randrange(10_000))
        rel = f"{rng.choice(FOLDERS)}/{name}{suffix}"
        if rel not in taken:
            taken.add(rel)
            return rel


def lost_group(
    engine: KeeperEngine, rng: random.Random, files: list[tuple[str, Picture]], best: int
) -> str | None:
    """Rank ``files``; the first ``best`` of them are right answers. None when one wins.

    Ids are dealt at random, so that winning a tie says nothing.
    """
    ids = rng.sample(range(1, len(files) + 1), len(files))
    taken: set[str] = set()
    placed = [random_place(rng, taken, picture.suffix) for _, picture in files]
    found = [
        candidate(number, picture, rel, mtime_ns(rng))
        for number, (_, picture), rel in zip(ids, files, placed, strict=True)
    ]
    winner = ids.index(engine.choose(found).keeper_id)
    if winner < best:
        return None
    return f"kept {files[winner][0]} ({placed[winner]}) over {files[0][0]} ({placed[0]})"


def copies_of(original: Picture, rng: random.Random) -> list[tuple[str, Picture]]:
    faults = rng.choices(FAULTS, k=rng.randint(1, 4))
    return [(fault, lesser_picture(original, fault, rng)) for fault in faults]


def test_the_phone_original_is_kept() -> None:
    engine = default_engine(MatchKind.SIMILAR_IMAGE)
    lost = []
    for number in range(SYNTHETIC_GROUPS):
        rng = random.Random(number)
        original = original_picture(rng, rng.choice(PHONE_SIZES))
        files = [("original", original), *copies_of(original, rng)]
        found = lost_group(engine, rng, files, 1)
        if found:
            lost.append(f"phones {number}: {found}")
    check("phones", lost, SYNTHETIC_GROUPS)


def test_a_camera_original_is_kept_raw_or_jpeg() -> None:
    """A raw file alone, or with the JPEG the camera wrote beside it: both are originals."""
    engine = default_engine(MatchKind.SIMILAR_IMAGE)
    lost = []
    for number in range(SYNTHETIC_GROUPS):
        rng = random.Random(number)
        jpeg = original_picture(rng, rng.choice(CAMERA_SIZES))
        jpeg = replace(jpeg, gps=None)
        raw = replace(
            jpeg,
            quality=None,
            codec=None,
            suffix=rng.choice(RAW_SUFFIXES),
            sharpness=jpeg.sharpness * rng.uniform(0.7, 1.1),
            size=jpeg.width * jpeg.height * 2,
        )
        originals = [("raw", raw), ("camera JPEG", jpeg)][: 1 + number % 2]
        found = lost_group(engine, rng, [*originals, *copies_of(jpeg, rng)], len(originals))
        if found:
            lost.append(f"cameras {number}: {found}")
    check("cameras", lost, SYNTHETIC_GROUPS)


def test_the_exact_copy_in_its_proper_folder_with_its_own_name_is_kept() -> None:
    engine = default_engine(MatchKind.EXACT)
    lost = []
    for number in range(SYNTHETIC_GROUPS):
        rng = random.Random(number)
        picture = original_picture(rng, rng.choice(PHONE_SIZES))
        own = f"{rng.choice(GOOD_FOLDERS)}/{rng.choice(CAMERA_NAMES).format(n=number)}.jpg"
        others: set[str] = set()
        while len(others) < rng.randint(1, 4):
            folder = rng.choice(FOLDERS)
            # In a proper folder a copy is told by its name; elsewhere it may have any name.
            names = COPY_NAMES if folder in GOOD_FOLDERS else NAMES
            others.add(f"{folder}/{rng.choice(names).format(n=number)}.jpg")
        placed = [own, *sorted(others - {own})]
        ids = rng.sample(range(1, len(placed) + 1), len(placed))
        found = [
            candidate(i, picture, rel, mtime_ns(rng)) for i, rel in zip(ids, placed, strict=True)
        ]
        winner = placed[ids.index(engine.choose(found).keeper_id)]
        if winner != own:
            lost.append(f"exact {number}: kept {winner} over {own}")
    check("exact_copies", lost, SYNTHETIC_GROUPS)


def test_the_sharpest_frame_of_a_burst_ranks_first() -> None:
    """Bursts are never decided automatically; only the order is suggested."""
    engine = default_engine(MatchKind.BURST)
    lost = []
    for number in range(SYNTHETIC_GROUPS):
        rng = random.Random(number)
        best = original_picture(rng, rng.choice(PHONE_SIZES))
        frames = [best] + [
            replace(best, sharpness=best.sharpness * rng.uniform(0.3, 0.85))
            for _ in range(rng.randint(1, 5))
        ]
        ids = rng.sample(range(1, len(frames) + 1), len(frames))
        stamp = mtime_ns(rng)
        found = [
            candidate(i, frame, f"DCIM/Camera/IMG_{1000 + i}.jpg", stamp)
            for i, frame in zip(ids, frames, strict=True)
        ]
        if engine.choose(found).keeper_id != ids[0]:
            lost.append(f"burst {number}: kept a softer frame")
    check("bursts", lost, SYNTHETIC_GROUPS)
