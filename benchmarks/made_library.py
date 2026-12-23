"""A made-up library of any size, written straight into the database without any media files.

Everything a search, a keeper rule or a plan reads is there: files in realistic folders,
metadata, and every cached feature, so that no step has to open a file. It is written through
the repositories and the formats of the program (``FilesRepo``, ``PerceptualMeta.to_bytes``,
``VideoSignature.to_bytes`` ...): a change of a format breaks this file and not its meaning.

What is in it (shares of all files): 80% pictures, 8% videos, 12% sounds.

- Pictures lie in folders of 20 to 2,000, one place each. Pictures of one place have related
  hashes, those of one scene of it more so, and a few of them are alike by chance, as in a
  real library. On top come exact copies, resized copies, bursts, one picture with thousands
  of copies, one burst of hundreds, and a few hundred screenshots of one app.
- Videos are made of scenes, and many have one of a few usual lengths. There are copies,
  clips, exact copies, Live Photo movies beside their stills, and a closing picture that many
  videos share.
- Every file was read before, so its exact hashes are known (a plan needs them).
- Sounds are albums with tags (some missing, misspelt or in the wrong character set) and voice
  notes, with copies of both.

The same number of files and seed give the same library with one version of numpy; another
version may make a few files differently, so compare results of the same kept library only. Files
are in the order a scan finds them, folder by folder, so a file's id is its place in that order.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileSignature,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    MediaType,
)
from mediasift.db._util import chunked
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    OpLogRepo,
    OpState,
    SessionKind,
    SessionState,
)
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo, ScanState
from mediasift.hashing import exact, sound_quality
from mediasift.hashing.audio_fp import AUDIO_FP_VERSION, FEATURE_AFP, HOP_SECONDS, Fingerprint
from mediasift.hashing.perceptual import (
    FEATURE_AHASH,
    FEATURE_COLOUR,
    FEATURE_DHASH,
    FEATURE_PHASH,
    FEATURE_PMETA,
    FEATURE_WHASH,
    PERCEPTUAL_VERSION,
    PerceptualMeta,
)
from mediasift.hashing.video import FEATURE_FRAMES, VIDEO_VERSION, VideoSignature
from mediasift.keeper import image_rules, video_rules
from mediasift.readers.registry import reader_for

FORMAT = 1
"""Raise this when the library is made differently, so that a kept one is made again."""
FACTS_FILE = "made.json"
MEDIA_FOLDER = "media"
LIBRARY_FOLDER = "library"

_BATCH = 4000
_START = datetime(2012, 1, 1)
_DAYS = 13 * 365
_BIG_COPIES, _BIG_BURST, _LOOKALIKES = 2000, 500, 300

_Hashes = NDArray[np.uint64]
_Ints = NDArray[np.int64]


@dataclass(slots=True)
class MadeFile:
    """One file as it goes into the library. ``content`` is equal for exact copies."""

    root: int
    rel_path: str
    media: MediaType
    size: int
    taken: datetime
    content: str
    metadata: MediaMetadata
    features: Callable[[], Iterable[tuple[str, int, bytes]]] = tuple


@dataclass(slots=True)
class Facts:
    """What was planted, for the benchmark to check what the searches found."""

    files: int = 0
    images: int = 0
    videos: int = 0
    sounds: int = 0
    exact_groups: int = 0
    similar_images: int = 0
    bursts: int = 0
    similar_videos: int = 0
    clips: int = 0
    similar_sounds: int = 0
    voice_notes: int = 0
    largest_copies: int = 0
    largest_burst: int = 0
    lookalikes: int = 0


# --------------------------------------------------------------------------- names

_PLACES = (
    "Alexandria",
    "صور العائلة",
    "Trip to the Red Sea with everybody from work, second week",
    "رحلة صيف طويلة إلى الساحل الشمالي مع العائلة والأصدقاء",
    "Birthday",
    "عيد ميلاد",
    "Camera",
    "Garden",
    "الأقصر وأسوان",
    "Conference",
)
_CAMERAS = (
    ("Apple", "iPhone 13", 4032, 3024),
    ("Apple", "iPhone 8", 4032, 3024),
    ("samsung", "SM-G991B", 4000, 3000),
    ("Google", "Pixel 7", 4080, 3072),
    ("Canon", "Canon EOS 80D", 6000, 4000),
    ("NIKON CORPORATION", "NIKON D3500", 6000, 4000),
    ("Xiaomi", "Redmi Note 10", 4624, 3472),
    ("HUAWEI", "VOG-L29", 3648, 2736),
)
_ARTISTS = (
    "Fairuz",
    "أم كلثوم",
    "عبد الحليم حافظ",
    "The Long Band Name That Does Not End",
    "محمد منير",
    "Amr Diab",
    "Quiet Rivers",
    "Night Bus",
    "Warda",
    "كايروكي",
    "Paper Kites Club",
    "Sayed Darwish",
)
_WORDS = (
    "night",
    "river",
    "حب",
    "قمر",
    "road",
    "city",
    "ليل",
    "song",
    "summer",
    "بحر",
    "window",
    "silver",
    "نور",
    "train",
    "letter",
    "حلم",
    "garden",
    "stone",
    "سفر",
    "blue",
)


def _place_name(number: int) -> str:
    return f"{_PLACES[number % len(_PLACES)]} {number // len(_PLACES) + 1}"


def _camera_name(camera: int, number: int, taken: datetime) -> str:
    """A file name as this camera writes it; ``number`` keeps it unique in its folder."""
    if camera in (0, 1):
        return f"IMG_{number:04d}.{'HEIC' if camera == 0 else 'JPG'}"
    if camera == 3:
        return f"PXL_{taken:%Y%m%d_%H%M%S}{number % 1000:03d}~{number}.jpg"
    if camera in (4, 5):
        return f"DSC{number:05d}.JPG"
    if camera == 7:
        return f"صورة {taken:%Y-%m-%d} رقم {number}.jpg"
    return f"IMG_{taken:%Y%m%d_%H%M%S}_{number}.jpg"


# --------------------------------------------------------------------------- numbers


def _flips(rng: np.random.Generator, rows: int, share: float) -> _Hashes:
    """Random 64-bit masks with about ``share`` of their bits set."""
    bits = rng.integers(0, 1 << 16, (rows, 64), dtype=np.uint16) < round(share * (1 << 16))
    return np.packbits(bits, axis=1).view(">u8").reshape(-1).astype(np.uint64)


def _random_hashes(rng: np.random.Generator, *shape: int) -> _Hashes:
    return rng.integers(0, 1 << 64, shape, dtype=np.uint64)


def _flipped(rng: np.random.Generator, hashes: _Hashes, share: float) -> _Hashes:
    """The hashes (rows, columns) with a share of their bits turned over."""
    return hashes ^ _flips(rng, hashes.size, share).reshape(hashes.shape)


def _folder_sizes(rng: np.random.Generator, total: int) -> _Ints:
    """Sizes of folders that add up to ``total``: 20 to 2,000, half of them under 120."""
    sizes: list[int] = []
    left = total
    while left > 0:
        size = int(min(max(20, rng.lognormal(math.log(120), 1.0)), 2000, left))
        sizes.append(size)
        left -= size
    return np.array(sizes, dtype=np.int64)


def _pick(rng: np.random.Generator, population: int, wanted: int) -> _Ints:
    return np.sort(rng.choice(population, size=min(wanted, population), replace=False))


# --------------------------------------------------------------------------- pictures


@dataclass(slots=True)
class _Pictures:
    """The originals, one row each; copies refer to them by row."""

    folder: _Ints
    camera: _Ints
    day: _Ints  # seconds from _START to the day of the folder
    taken: _Ints  # seconds since _START
    hashes: _Hashes  # (rows, 4): aHash, dHash, pHash, wHash
    colour: NDArray[np.uint8]
    burst: NDArray[np.bool_]  # the row continues the burst of the row before


def _originals(rng: np.random.Generator, total: int, facts: Facts) -> _Pictures:
    sizes = _folder_sizes(rng, total)
    folder = np.repeat(np.arange(len(sizes)), sizes)
    place = _random_hashes(rng, len(sizes), 4)
    place_colour = rng.integers(30, 226, (len(sizes), 48))
    # About eight pictures of each scene, one scene after the other.
    fresh = rng.random(total) < 1 / 8
    fresh[np.flatnonzero(np.diff(folder, prepend=-1))] = True
    scene_of = np.cumsum(fresh) - 1
    scene_folder = folder[fresh]
    scene = _flipped(rng, place[scene_folder], 0.20)
    scene_colour = place_colour[scene_folder] + rng.integers(-40, 41, (len(scene_folder), 48))
    hashes = _flipped(rng, scene[scene_of], 0.15)
    colour = scene_colour[scene_of] + rng.integers(-12, 13, (total, 48))

    burst = _bursts(rng, folder, total, facts)
    _follow(rng, hashes, colour, burst)
    camera = rng.integers(0, len(_CAMERAS), len(sizes))[folder]
    steps = np.where(burst, 1, rng.integers(20, 900, total))
    day = np.sort(rng.integers(0, _DAYS, len(sizes)))[folder] * 86_400
    within = np.cumsum(steps)
    first = np.flatnonzero(np.diff(folder, prepend=-1))
    taken = day + 8 * 3600 + within - np.repeat(within[first], sizes)
    return _Pictures(
        folder, camera, day, taken, hashes, np.clip(colour, 0, 255).astype(np.uint8), burst
    )


def _bursts(rng: np.random.Generator, folder: _Ints, total: int, facts: Facts) -> NDArray[np.bool_]:
    """Which rows continue a burst: a tenth of the pictures, in runs of 3 to 10, and one long
    run in the largest folder that holds it."""
    burst = np.zeros(total, dtype=np.bool_)
    starts = _pick(rng, total, total // 60)
    lengths = rng.integers(3, 11, len(starts))
    for start, length in zip(starts.tolist(), lengths.tolist(), strict=True):
        burst[start + 1 : start + length] = True
    counts = np.bincount(folder)
    largest = int(np.argmax(counts))
    long = min(_BIG_BURST, total // 200, int(counts[largest]))
    if long > 2:
        first = int(np.searchsorted(folder, largest))
        burst[first : first + long] = True
    burst &= np.diff(folder, prepend=-1) == 0  # a burst stays in its folder
    edges = np.flatnonzero(~burst)
    runs = np.diff(np.append(edges, total))
    facts.bursts = int(np.count_nonzero(runs > 1))
    facts.largest_burst = int(runs.max())
    return burst


def _follow(
    rng: np.random.Generator,
    hashes: _Hashes,
    colour: NDArray[np.int64],
    burst: NDArray[np.bool_],
) -> None:
    """Make every picture of a burst look like the one before it."""
    rows = np.flatnonzero(burst)
    steps = _flips(rng, len(rows) * 4, 0.10).reshape(-1, 4)
    shades = rng.integers(-3, 4, (len(rows), 48))
    for at, row in enumerate(rows.tolist()):
        hashes[row] = hashes[row - 1] ^ steps[at]
        colour[row] = colour[row - 1] + shades[at]


_ORIGINAL, _EXACT, _VARIANT, _BIG, _ALIKE = range(5)


def _pictures(rng: np.random.Generator, total: int, facts: Facts) -> tuple[list[MadeFile], int]:
    """Every picture of the library, and how many of the originals have a Live Photo movie."""
    big = min(_BIG_COPIES, total // 40)
    alike = min(_LOOKALIKES, total // 250)
    copies, variants = 2 * (total // 50), 2 * (total // 30)
    originals = total - big - alike - copies - variants
    made = _originals(rng, originals, facts)
    sources = np.concatenate(
        [
            np.arange(originals),
            np.repeat(_pick(rng, originals - 2, copies // 2) + 1, 2),
            np.repeat(_pick(rng, originals - 2, variants // 2) + 1, 2),
            np.zeros(big, dtype=np.int64),
            np.full(alike, originals - 1),
        ]
    )
    roles = np.repeat(np.arange(5), [originals, copies, variants, big, alike])
    hashes = made.hashes[sources]
    colour = made.colour[sources].astype(np.int64)
    for role, share in ((_VARIANT, 0.02), (_ALIKE, 0.03)):
        chosen = roles == role
        hashes[chosen] = _flipped(rng, hashes[chosen], share)
        colour[chosen] += rng.integers(-3, 4, (int(chosen.sum()), 48))
    shades = np.clip(colour, 0, 255).astype(np.uint8)
    facts.similar_images = len(set(sources[roles == _VARIANT].tolist()))
    facts.exact_groups += len(set(sources[roles == _EXACT].tolist())) + (big > 1)
    facts.largest_copies, facts.lookalikes = big, alike
    grouped = np.zeros(originals, dtype=np.bool_)
    grouped[sources[originals:]] = True
    grouped |= made.burst | np.append(made.burst[1:], False)
    numbers = _Numbers(rng, total)
    files = [
        _picture(at, int(sources[at]), int(roles[at]), made, numbers, hashes, shades, grouped)
        for at in range(total)
    ]
    return files, originals


@dataclass(slots=True)
class _Numbers:
    """Random numbers drawn for all pictures at once: one at a time takes minutes."""

    size: _Ints
    chance: NDArray[np.float64]  # (rows, 4), 0 to 1
    detail: NDArray[np.uint8]

    def __init__(self, rng: np.random.Generator, rows: int) -> None:
        self.size = rng.integers(1_200_000, 9_000_000, rows)
        self.chance = rng.random((rows, 4))
        self.detail = rng.integers(60, 180, (512, 448), dtype=np.uint8)


def _picture(
    at: int,
    source: int,
    role: int,
    made: _Pictures,
    numbers: _Numbers,
    hashes: _Hashes,
    colour: NDArray[np.uint8],
    grouped: NDArray[np.bool_],
) -> MadeFile:
    exact_copy = role in (_EXACT, _BIG)
    own = source if exact_copy else at  # an exact copy has every number of its source
    chance = numbers.chance[own]
    folder = int(made.folder[source])
    taken = _START + timedelta(seconds=int(made.taken[source]))
    make, model, width, height = _CAMERAS[int(made.camera[source])]
    size = int(numbers.size[own])
    name = _camera_name(int(made.camera[source]), source, taken)
    month = _START + timedelta(seconds=int(made.day[source]))
    path = f"{month:%Y}/{month:%Y-%m} {_place_name(folder)}/{name}"
    root = 1
    has_exif = bool(chance[0] < 0.8) or bool(made.burst[source])
    if role == _VARIANT:
        width, height, size = 1600, 1200, size // 12
        has_exif = False
        if chance[3] < 0.2 and at % 2 and name.startswith("IMG_"):
            path = f"{Path(path).parent.as_posix()}/IMG_E{source:04d}.JPG"
        else:
            root, path = 2, f"WhatsApp Images/{taken:%Y-%m}/IMG-{taken:%Y%m%d}-WA{at:06d}.jpg"
    elif role == _EXACT:
        root, path = 2, f"نسخة احتياطية/{folder // 40}/{folder}/{at} {name}"
    elif role == _BIG:
        root = 2
        path = f"Downloads/{at // 50}/{Path(name).stem} ({at}){Path(name).suffix}"
    elif role == _ALIKE:
        width, height, has_exif = 1080, 2400, False
        path = f"Screenshots/Screenshot_{taken:%Y%m%d}-{at:06d}.png"
    facts = {"mode": "RGB", "has_icc": False, "n_frames": 1, "has_exif": has_exif}
    if not path.lower().endswith((".png", ".heic")):
        facts["jpeg_quality_estimate"] = 70 if role == _VARIANT else 88 + int(chance[1] * 9)
    metadata = MediaMetadata(
        width=width,
        height=height,
        orientation=1 if has_exif else None,
        taken_at=taken if has_exif else None,
        taken_source="exif" if has_exif else None,
        camera_make=make if has_exif else None,
        camera_model=model if has_exif else None,
        gps_lat=30.0 + chance[2] if has_exif and chance[2] < 0.5 else None,
        gps_lon=31.0 + chance[2] if has_exif and chance[2] < 0.5 else None,
        codec="PNG" if role == _ALIKE else "HEIF" if path.endswith("HEIC") else "JPEG",
        extra=facts,
    )

    def features() -> Iterator[tuple[str, int, bytes]]:
        values = hashes[at].astype(">u8")
        names = (FEATURE_AHASH, FEATURE_DHASH, FEATURE_PHASH, FEATURE_WHASH)
        for feature, value in zip(names, values, strict=True):
            yield feature, PERCEPTUAL_VERSION, value.tobytes()
        yield FEATURE_COLOUR, PERCEPTUAL_VERSION, colour[at].tobytes()
        low = role == _ORIGINAL and not grouped[at] and chance[3] > 0.99
        meta = PerceptualMeta(
            trimmed=role == _ALIKE,
            low_detail=low,
            box=(0.0, 0.0, 1.0, 1.0),
            aspect=width / height,
            detail=2.0 if low else 20.0 + 40.0 * float(chance[1]),
            full_phash=values[2].tobytes(),
        )
        yield FEATURE_PMETA, PERCEPTUAL_VERSION, meta.to_bytes()
        measured = {
            image_rules.FEATURE_SHARPNESS: 200.0 + 900.0 * float(chance[1]),
            image_rules.FEATURE_EXPOSURE: 0.03 * float(chance[2]),
        }
        for feature, version in image_rules.QUALITY_VERSIONS.items():
            yield feature, version, image_rules.encode(measured[feature])
        # Really measured for some pictures of similar groups only; which of these are in one is
        # partly chance, and one that lacked it would be read.
        levels = numbers.detail[own % 512].tobytes()
        for feature, version in image_rules.DETAIL_VERSIONS.items():
            yield feature, version, levels + np.float32(0.9).tobytes()

    content = f"image {own}"
    return MadeFile(root, path, MediaType.IMAGE, size, taken, content, metadata, features)


# --------------------------------------------------------------------------- videos


def _sound(seed: Sequence[int], seconds: float) -> Fingerprint:
    """The fingerprint of a sound of its own. Neighbouring values share most bits, as the
    frames they are made from overlap by seven eighths."""
    rng = np.random.default_rng(seed)
    length = max(1, round(seconds / HOP_SECONDS))
    a, b, c = rng.integers(0, 1 << 32, (3, length), dtype=np.uint32)
    changes = a & b & c
    changes[0] = a[0]
    silent = np.zeros(length, dtype=np.bool_)
    silent[-min(8, length // 4) :] = length >= 4
    return Fingerprint(np.bitwise_xor.accumulate(changes), silent)


def _encoded_again(seed: Sequence[int], sound: Fingerprint, share: float) -> Fingerprint:
    """A copy with a few bits turned over, starting one step later."""
    rng = np.random.default_rng(seed)
    bits = rng.integers(0, 256, (len(sound), 32), dtype=np.uint8) < round(share * 256)
    flips = np.packbits(bits, axis=1).view(">u4").reshape(-1).astype(np.uint32)
    values = np.concatenate([sound.values[:1], (sound.values ^ flips)[:-1]])
    return Fingerprint(values, sound.silent.copy())


def _frames(seed: int, number: int, seconds: float) -> VideoSignature:
    """The signature of a video of its own: scenes of 2 to 8 seconds that hardly change."""
    rng = np.random.default_rng([seed, 1, number])
    interval = 0.5 if seconds <= 3600 else 0.5 * math.ceil(seconds / 3600)
    samples = max(1, int(seconds / interval))
    scene = np.cumsum(rng.random(samples) < 0.1)
    bases = _random_hashes(rng, int(scene[-1]) + 1, 2)
    if rng.random() < 0.04:  # the closing picture an app adds to what is shared
        bases[-1] = np.random.default_rng([seed, 2]).integers(0, 1 << 64, 2, dtype=np.uint64)
    hashes = _flipped(rng, bases[scene], 0.02)
    usable = (rng.random(int(scene[-1]) + 1) > 0.04)[scene]
    times = np.round(np.arange(samples) * interval, 3)
    return VideoSignature(0, seconds, interval, times, hashes[:, 0], hashes[:, 1], usable)


def _cut(whole: VideoSignature, first: int, samples: int, rng: np.random.Generator) -> Any:
    """A part of a video, saved again (the whole of it for a plain copy)."""
    part = slice(first, first + samples)
    size = len(whole.phash[part])
    return VideoSignature(
        0,
        whole.duration if size == len(whole) else size * whole.interval,
        whole.interval,
        whole.times[:size],
        whole.phash[part] ^ _flips(rng, size, 0.03),
        whole.dhash[part] ^ _flips(rng, size, 0.03),
        whole.usable[part],
    )


def _video_seconds(rng: np.random.Generator, total: int) -> NDArray[np.float64]:
    """Lengths: a third are the 15, 30 or 60 seconds of stories, the rest mostly under a
    minute, one in 2,000 an hour or more."""
    seconds = np.clip(rng.lognormal(math.log(22), 0.9, total), 2.5, 900)
    stories = rng.random(total) < 0.33
    usual = rng.choice([15.0, 30.0, 60.0], total) + rng.integers(0, 4, total) / 25
    seconds = np.where(stories, usual, seconds)
    seconds[rng.random(total) < 1 / 2000] = 4000.0
    return np.round(seconds, 2)


def _videos(
    rng: np.random.Generator, seed: int, total: int, stills: list[MadeFile], facts: Facts
) -> list[MadeFile]:
    live, copies, clips, same = total // 7, total // 12, total // 25, total // 30
    originals = total - live - copies - clips - same
    seconds = _video_seconds(rng, originals)
    silent = rng.random(originals) < 0.12
    size = (seconds * rng.integers(900_000, 2_200_000, originals)).astype(np.int64)
    taken = np.sort(rng.integers(0, _DAYS * 86_400, originals))
    facts.similar_videos, facts.clips = copies, 0
    facts.exact_groups += same
    files = [
        _video(seed, n, seconds[n], bool(silent[n]), int(size[n]), int(taken[n]), "original")
        for n in range(originals)
    ]
    for n in _pick(rng, originals, copies).tolist():
        files.append(
            _video(seed, n, seconds[n], bool(silent[n]), int(size[n]), int(taken[n]), "copy")
        )
    long = np.flatnonzero((seconds > 20) & (seconds < 1000))
    for n in rng.choice(long, clips).tolist() if len(long) else ():
        facts.clips += 1
        made = _video(seed, n, seconds[n], bool(silent[n]), int(size[n]), int(taken[n]), "clip")
        made.rel_path = f"{Path(made.rel_path).with_suffix('')}-{facts.clips}.mp4"
        files.append(made)
    for n in _pick(rng, originals, same).tolist():
        files.append(
            _video(seed, n, seconds[n], bool(silent[n]), int(size[n]), int(taken[n]), "same")
        )
    chosen = _pick(rng, len(stills), live)
    for n in chosen.tolist():
        files.append(_live_movie(seed, originals + n, stills[n]))
    return files


def _video(
    seed: int, number: int, seconds: float, silent: bool, size: int, taken_at: int, role: str
) -> MadeFile:
    taken = _START + timedelta(seconds=taken_at)
    make, model, *_ = _CAMERAS[number % len(_CAMERAS)]
    name = f"VID_{taken:%Y%m%d_%H%M%S}_{number}.mp4"
    path = f"Videos/{taken:%Y-%m}/{name}"
    width, height, shared = 1920, 1080, role in ("copy", "clip")
    if shared:
        width, height, size = 848, 480, size // 8
        path = f"WhatsApp Video/{role}/{number // 200}/VID-{taken:%Y%m%d}-WA{number:06d}.mp4"
    elif role == "same":
        path = f"نسخة احتياطية/فيديو/{number // 100}/{name}"
    if role == "clip":
        size = size // 3 + number
    metadata = _video_metadata(
        seconds if role != "clip" else _clip_samples(seconds) * 0.5,
        width,
        height,
        size,
        silent,
        None if shared else (taken, make, model),
    )

    def features() -> Iterator[tuple[str, int, bytes]]:
        whole = _frames(seed, number, seconds)
        sound = _sound([seed, 3, number], seconds)
        rng = np.random.default_rng([seed, 4, number, len(role)])
        if role == "copy":
            whole = _cut(whole, 0, len(whole), rng)
            sound = _encoded_again([seed, 5, number], sound, 0.05)
        elif role == "clip":
            samples = _clip_samples(seconds)
            first = int(rng.integers(0, len(whole) - samples + 1))
            start = round(first * whole.interval / HOP_SECONDS)
            end = start + round(samples * whole.interval / HOP_SECONDS)
            whole = _cut(whole, first, samples, rng)
            sound = Fingerprint(sound.values[start:end], sound.silent[start:end])
        yield FEATURE_FRAMES, VIDEO_VERSION, whole.to_bytes()
        yield FEATURE_AFP, AUDIO_FP_VERSION, (Fingerprint.empty() if silent else sound).to_bytes()
        yield _video_detail(number)

    content = f"video {number} {'original' if role == 'same' else role}"
    root = 1 if role == "original" else 2
    return MadeFile(root, path, MediaType.VIDEO, size, taken, content, metadata, features)


def _clip_samples(seconds: float) -> int:
    """Samples of a clip, one every half second: a third of the video it was cut from."""
    return max(8, int(seconds / 0.5) // 3)


def _video_detail(number: int) -> tuple[str, int, bytes]:
    values = [0.9 - 0.02 * (number % 5)] * len(video_rules.DETAIL_SCALES)
    return (
        video_rules.FEATURE_DETAIL,
        video_rules.DETAIL_VERSION,
        video_rules.encode_detail(values),
    )


def _video_metadata(
    seconds: float,
    width: int,
    height: int,
    size: int,
    silent: bool,
    camera: tuple[datetime, str, str] | None,
) -> MediaMetadata:
    rate = int(size * 8 / seconds)
    return MediaMetadata(
        width=width,
        height=height,
        taken_at=None if camera is None else camera[0],
        taken_source=None if camera is None else "container",
        camera_make=None if camera is None else camera[1],
        camera_model=None if camera is None else camera[2],
        codec="h264",
        duration_ms=int(seconds * 1000),
        bitrate=rate,
        extra={
            "rotation": 0,
            "fps": 30.0,
            "vfr": False,
            "has_audio": not silent,
            "audio_codec": None if silent else "aac",
            "container": "mov",
            "video_bitrate": int(rate * 0.95),
            "bit_depth": 8,
            "hdr": False,
            "encoder": None if camera is not None else "Lavf60.3.100",
        },
    )


def _live_movie(seed: int, number: int, still: MadeFile) -> MadeFile:
    """The movie of a Live Photo, beside its still and named like it."""
    path = Path(still.rel_path).with_suffix(".MOV").as_posix()
    seconds = 2.5 + (number % 12) / 24
    size = 3_000_000 + number
    camera = (still.taken, "Apple", "iPhone 13")
    metadata = _video_metadata(seconds, 1440, 1080, size, False, camera)

    def features() -> Iterator[tuple[str, int, bytes]]:
        yield FEATURE_FRAMES, VIDEO_VERSION, _frames(seed, number, seconds).to_bytes()
        yield FEATURE_AFP, AUDIO_FP_VERSION, _sound([seed, 3, number], seconds).to_bytes()
        yield _video_detail(number)

    return MadeFile(
        still.root,
        path,
        MediaType.VIDEO,
        size,
        still.taken,
        f"live {number}",
        metadata,
        features,
    )


# --------------------------------------------------------------------------- sounds


def _title(number: int) -> str:
    first, second = number % len(_WORDS), number // len(_WORDS) % len(_WORDS)
    return f"{_WORDS[first]} {_WORDS[second]} {number // len(_WORDS) ** 2 + 1}"


def _songs_and_notes(
    rng: np.random.Generator, seed: int, total: int, facts: Facts
) -> list[MadeFile]:
    notes = total * 3 // 10
    copies, same, note_copies, versions = total // 12, total // 30, total // 25, total // 40
    songs = total - notes - copies - same - note_copies - versions
    lengths = np.round(np.clip(rng.normal(235, 50, songs), 60, 700), 1)
    note_lengths = np.round(np.clip(rng.lognormal(math.log(14), 0.9, notes), 3, 580), 1)
    chance = rng.random(songs)
    files = [_song(seed, n, float(lengths[n]), chance[n], "original") for n in range(songs)]
    for role, wanted in (("copy", copies), ("same", same), ("version", versions)):
        files += [
            _song(seed, n, float(lengths[n]), chance[n], role)
            for n in _pick(rng, songs, wanted).tolist()
        ]
    files += [_note(seed, n, float(note_lengths[n]), False) for n in range(notes)]
    chosen = _pick(rng, notes, note_copies).tolist()
    files += [_note(seed, n, float(note_lengths[n]), True) for n in chosen]
    facts.similar_sounds, facts.voice_notes = copies, len(chosen)
    facts.exact_groups += same
    return files


def _song(seed: int, number: int, seconds: float, chance: float, role: str) -> MadeFile:
    album_number, track = divmod(number, 12)
    singer = album_number % (len(_ARTISTS) * 12)
    artist = f"{_ARTISTS[singer % len(_ARTISTS)]} {singer // len(_ARTISTS) + 1}"
    album = f"{_title(album_number * 7)} album"
    title: str | None = _title(number)
    shown_artist: str | None = artist
    if role == "original" and chance < 0.02:
        shown_artist = f" {artist.upper()}"
    elif role == "original" and 0.02 < chance < 0.04:
        # Arabic text in the character set of old programs, read as if it were Western.
        shown_artist = "أغاني قديمة".encode("cp1256").decode("latin-1")
    elif role == "original" and 0.04 < chance < 0.06:
        title = None
    ext, codec, rate = (".flac", "flac", 900_000) if chance > 0.9 else (".mp3", "mp3", 320_000)
    path = f"{artist}/{album}/{track + 1:02d} {_title(number)}{ext}"
    if role in ("copy", "version"):
        ext, codec, rate = ".m4a", "aac", 128_000
        path = f"Phone/{role}/{number // 300}/{number} {_title(number)}{ext}"
    elif role == "same":
        path = f"Old disc/{number // 100}/{number} {_title(number)}{ext}"
    seconds = seconds + 40.0 if role == "version" else seconds
    size = int(seconds * rate / 8) + number * 3
    taken = _START + timedelta(days=number % _DAYS)
    metadata = MediaMetadata(
        codec=codec,
        duration_ms=int(seconds * 1000),
        bitrate=rate,
        artist=shown_artist,
        album=album,
        title=title,
        track=None if chance < 0.01 else f"{track + 1}/12",
        extra={
            "lossless": codec == "flac",
            "has_cover": role == "original",
            "sample_rate": 44_100,
            "channels": 2,
            "container": codec,
            "genre": "Pop",
        },
    )

    def features() -> Iterator[tuple[str, int, bytes]]:
        kind = 8 if role == "version" else 6
        sound = _sound([seed, kind, number], seconds)
        if role == "copy":
            sound = _encoded_again([seed, 7, number], sound, 0.06)
        yield FEATURE_AFP, AUDIO_FP_VERSION, sound.to_bytes()
        yield _sound_quality(number, None if codec == "flac" else 16_000 if ext == ".m4a" else None)

    content = f"song {number} {'original' if role == 'same' else role}"
    return MadeFile(3, path, MediaType.AUDIO, size, taken, content, metadata, features)


def _sound_quality(number: int, wall: int | None) -> tuple[str, int, bytes]:
    bands = sound_quality.BANDS
    levels = np.linspace(-20 - number % 7, -80, bands).astype(int)
    profile = sound_quality.SoundProfile(tuple(levels.tolist()), wall, -10, False, (40,) * bands)
    return sound_quality.FEATURE_SOUND, sound_quality.SOUND_VERSION, profile.to_bytes()


def _note(seed: int, number: int, seconds: float, copy: bool) -> MadeFile:
    taken = _START + timedelta(days=number % _DAYS, seconds=number % 80_000)
    name = f"PTT-{taken:%Y%m%d}-WA{number:06d}"
    path = f"WhatsApp Voice Notes/{taken:%Y%m}/{name}.opus"
    codec, rate = "opus", 16_000
    if copy:
        codec, rate = "mp3", 64_000
        path = f"Phone/voice/{number // 200}/{name}.mp3"
    metadata = MediaMetadata(
        codec=codec,
        duration_ms=int(seconds * 1000),
        bitrate=rate,
        extra={
            "lossless": False,
            "has_cover": False,
            "sample_rate": 48_000,
            "channels": 1,
            "container": "ogg" if codec == "opus" else "mp3",
        },
    )

    def features() -> Iterator[tuple[str, int, bytes]]:
        sound = _sound([seed, 9, number], seconds)
        if copy:
            sound = _encoded_again([seed, 10, number], sound, 0.05)
        yield FEATURE_AFP, AUDIO_FP_VERSION, sound.to_bytes()
        yield _sound_quality(number, None)

    size = int(seconds * rate / 8) + number * 3 + 1
    content = f"note {number} {copy}"
    return MadeFile(3, path, MediaType.AUDIO, size, taken, content, metadata, features)


# --------------------------------------------------------------------------- writing


@dataclass(slots=True)
class _Writer:
    """Puts files into the database a batch at a time, with ids that follow their order."""

    db: Database
    scan_id: int
    roots: list[int]
    with_features: bool
    ids: Iterator[int] = field(default_factory=lambda: count(1))

    def write(self, files: Iterable[MadeFile]) -> None:
        found, known = FilesRepo(self.db), FeaturesRepo(self.db)
        for number, batch in enumerate(chunked(files, _BATCH)):
            signatures = [_signature(made) for made in batch]
            ids = [next(self.ids) for _ in batch]
            with self.db.transaction():
                found.upsert_many(
                    (
                        FoundFile(self.roots[made.root - 1], Path(made.rel_path), made.media, sig)
                        for made, sig in zip(batch, signatures, strict=True)
                    ),
                    self.scan_id,
                )
                MetadataRepo(self.db).put_many(map(_metadata_row, batch, signatures, ids))
                if self.with_features:
                    known.put_many(
                        value
                        for made, sig, file_id in zip(batch, signatures, ids, strict=True)
                        for value in _feature_rows(made, sig, file_id)
                    )
            last = found.get(ids[-1])
            if last.rel_path != Path(batch[-1].rel_path):
                raise RuntimeError(f"batch {number}: two made-up files have the same path")


def _signature(made: MadeFile) -> FileSignature:
    stamp = int((made.taken - datetime(1970, 1, 1)).total_seconds()) * 1_000_000_000
    return FileSignature(made.size, stamp)


def _metadata_row(made: MadeFile, sig: FileSignature, file_id: int) -> MetadataValue:
    reader = reader_for(made.rel_path)
    assert reader is not None
    return MetadataValue(
        file_id, reader.name, reader.version, made.metadata, sig.size, sig.mtime_ns
    )


def _feature_rows(made: MadeFile, sig: FileSignature, file_id: int) -> Iterator[FeatureValue]:
    values = list(made.features())
    digest = hashlib.blake2b(made.content.encode(), digest_size=exact.DIGEST_SIZE).digest()
    values.append((exact.FEATURE_FULL, exact.FULL_VERSION, digest))
    digest = hashlib.blake2b(b"start" + digest, digest_size=exact.DIGEST_SIZE).digest()
    values.append((exact.FEATURE_PARTIAL, exact.PARTIAL_VERSION, digest))
    for name, version, value in values:
        yield FeatureValue(file_id, name, version, value, sig.size, sig.mtime_ns)


def make_files(files: int, seed: int) -> tuple[list[MadeFile], Facts]:
    """Every file of the library in the order of a scan, and what was planted."""
    facts = Facts(files=files)
    rng = np.random.default_rng([seed, files])
    facts.videos, facts.sounds = files * 8 // 100, files * 12 // 100
    facts.images = files - facts.videos - facts.sounds
    pictures, originals = _pictures(rng, facts.images, facts)
    stills = [made for made in pictures[:originals] if made.rel_path.endswith(("HEIC", "JPG"))]
    videos = _videos(rng, seed, facts.videos, stills, facts)
    found = [*pictures, *videos, *_songs_and_notes(rng, seed, facts.sounds, facts)]
    found.sort(key=lambda made: (made.root, made.rel_path))
    return found, facts


def _start(folder: Path) -> tuple[Database, int, list[int]]:
    for name in ("Pictures", "Phone", "Music"):
        (folder / MEDIA_FOLDER / name).mkdir(parents=True, exist_ok=True)
    db = Database.open(folder / LIBRARY_FOLDER)
    db.execute("PRAGMA cache_size = -400000")  # the index of random values is large
    roots = [
        RootsRepo(db).add(folder / MEDIA_FOLDER / name).id
        for name in ("Pictures", "Phone", "Music")
    ]
    return db, ScansRepo(db).start(), roots


def make_library(folder: Path, files: int, seed: int = 9) -> Facts:
    """Write a library of ``files`` files with all their features into the empty ``folder``."""
    found, facts = make_files(files, seed)
    db, scan_id, roots = _start(folder)
    with db:
        _Writer(db, scan_id, roots, True).write(found)
        ScansRepo(db).finish(scan_id, ScanState.DONE, {"seen": files})
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    _write_facts(folder, facts, files, seed)
    return facts


def make_lists(folder: Path, files: int, seed: int = 9, operations: int = 10_000) -> Facts:
    """Write a library with as many groups as files, all decided, and a long history.

    For what the lists cost: there are no features, so nothing can be searched in it. The
    groups are pairs and threes of any files, stored as exact copies.
    """
    found, facts = make_files(files, seed)
    db, scan_id, roots = _start(folder)
    with db:
        _Writer(db, scan_id, roots, False).write(found)
        ScansRepo(db).finish(scan_id, ScanState.DONE, {"seen": files})
        sizes = [made.size for made in found]
        repo = MatchesRepo(db)
        repo.replace_run(MatchKind.EXACT, _any_groups(sizes), matcher="made up", matcher_version=1)
        decided = (
            Decision(
                group.id,
                member.file_id,
                Choice.REMOVE if place else Choice.KEEP,
                DecisionSource.AUTO,
                "duplicate of another file" if place else "kept: in Pictures, shorter path",
            )
            for group in repo.iter_groups(MatchKind.EXACT)
            for place, member in enumerate(group.members)
        )
        repo.set_decisions(decided)
        _history(db, folder, operations)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    _write_facts(folder, facts, files, seed)
    return facts


def _any_groups(sizes: Sequence[int]) -> Iterator[MatchGroup]:
    files = len(sizes)
    for number in range(files):
        ids = {
            number,
            (number * 7 + 3) % files,
            (number * 13 + 5) % files if number % 3 else number,
        }
        ids.add((number + 1) % files)
        members = tuple(MatchMember(place + 1) for place in sorted(ids)[: 2 + number % 2])
        frees = sum(sizes[member.file_id - 1] for member in members[1:])
        yield MatchGroup(MatchKind.EXACT, members, reclaimable_bytes=frees)


def _history(db: Database, folder: Path, operations: int) -> None:
    """Sessions of 50 removals each. One transaction for all: this log protects no file."""
    log = OpLogRepo(db)
    each = 50
    top = folder / MEDIA_FOLDER / "Pictures"
    with db.transaction():
        for number in range(operations // each):
            session = log.create_session(
                SessionKind.REMOVE, summary={"backend": "quarantine", "kind": "exact"}
            )
            for place in range(each):
                name = f"صورة {number} {place}.jpg"
                log.add_operation(
                    session.id,
                    NewOperation(
                        OpAction.REMOVE,
                        "quarantine",
                        top / "2019" / name,
                        top / ".mediasift-quarantine" / str(session.id) / name,
                        file_id=number * each + place + 1,
                        signature=FileSignature(4_000_000, 1_600_000_000_000_000_000),
                        full_hash=bytes(32),
                    ),
                    state=OpState.DONE,
                )
            summary = {"counts": {"done": each}, "bytes_freed": 4_000_000 * each}
            log.set_session_state(session.id, SessionState.DONE, summary=summary)


# --------------------------------------------------------------------------- kept libraries


def _write_facts(folder: Path, facts: Facts, files: int, seed: int) -> None:
    text = json.dumps({"format": FORMAT, "files": files, "seed": seed, "facts": plain(facts)})
    (folder / FACTS_FILE).write_text(text + "\n", encoding="utf-8")


def plain(facts: Facts) -> dict[str, int]:
    return {name: getattr(facts, name) for name in Facts.__dataclass_fields__}


def kept(folder: Path, files: int, seed: int = 9) -> Facts | None:
    """What is in the finished library that was made in ``folder`` before, or None when there
    is none, or it was made for other numbers or by an older version of this file."""
    try:
        found = json.loads((folder / FACTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if [found.get(name) for name in ("format", "files", "seed")] != [FORMAT, files, seed]:
        return None
    return Facts(**found["facts"])
