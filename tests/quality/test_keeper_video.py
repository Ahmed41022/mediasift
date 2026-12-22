"""How often the best version of a video is the one suggested to keep, as regression tests.

Two sets of groups, each with one planted best version, in folders and under names that more
often than not speak against it:

- **real files**: eight originals like those of phones, cameras, a screen recorder and a web
  site, each with every copy of ``_copies`` that makes sense for it, written by ffmpeg and read by
  the real reader. The files are shared between the groups; the places are not.
- **synthetic groups** (``tests/keeper/video_sets.py``): numbers without files, so there can be
  many, once with what a look at the frames would show and once without.

The floors are in floors_keeper_video.json; a drop below one fails here and needs a logged
decision. Every group that is lost is printed.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper import default_engine
from mediasift.keeper.engine import Candidate
from mediasift.keeper.video_rules import look_at_detail, needs_a_look
from mediasift.readers.video import VideoReader
from tests.keeper.helpers import cand
from tests.keeper.video_sets import (
    GAPS,
    PlantedGroup,
    lost_groups,
    metadata_only,
    place,
    planted_group,
    planted_groups,
)
from tests.media.video import (
    camera_video,
    converted,
    cut_at_keyframe,
    encoder_problem,
    no_audio,
    requires_ffmpeg,
    tagged,
    to_container,
)

FLOORS = json.loads(Path(__file__).with_name("floors_keeper_video.json").read_text("utf-8"))
ENGINE = default_engine(MatchKind.SIMILAR_VIDEO)

SMALL, LARGE, HUGE = (240, 136), (720, 406), (960, 540)
"""Smaller and larger than the originals, which are 480x270."""
CAMERA_TAGS = {
    "creation_time": "2024-06-01T12:34:56Z",
    "com.apple.quicktime.make": "Maker",
    "com.apple.quicktime.model": "Phone 9",
    "com.apple.quicktime.location.ISO6709": "+30.0444+031.2357+020.000/",
}
DATE_TAGS = {"creation_time": "2024-06-01T12:34:56Z"}
CONVERSION_TAGS = {"creation_time": "2024-09-09T09:09:09Z"}


@dataclass(frozen=True)
class Original:
    """How one original is made. ``rate`` is in bits a second."""

    source: str
    rate: int
    encoder: str = "libx264"
    fps: int = 30
    grain: int = 8
    pixel_format: str = "yuv420p"
    hdr: bool = False
    tags: Mapping[str, str] | None = None
    suffix: str = ".mp4"


ORIGINALS: Mapping[str, Original] = {
    "phone h264": Original("mandelbrot", 1_700_000, tags=CAMERA_TAGS),
    "phone hevc": Original("testsrc2", 1_000_000, "libx265", tags=CAMERA_TAGS),
    "phone hevc hdr 60": Original(
        "mandelbrot", 1_300_000, "libx265", 60, 8, "yuv420p10le", True, CAMERA_TAGS
    ),
    "action camera 60": Original("testsrc2", 2_600_000, fps=60, tags=DATE_TAGS),
    "old camera mjpeg": Original("testsrc2", 6_000_000, "mjpeg", 30, 4, "yuvj420p", suffix=".avi"),
    "old phone mpeg-4": Original("mandelbrot", 1_700_000, "mpeg4", tags=DATE_TAGS),
    "screen": Original("testsrc2", 250_000, grain=0, tags=DATE_TAGS),
    "web": Original("mandelbrot", 450_000, grain=2),
}
H264_RATE = {"libx265": 1.6, "mjpeg": 0.25, "mpeg4": 0.6}
"""Times the original's rate that H.264 gets for a picture about as good."""

Make = Callable[[Path, Path], Path]


def _copies(spec: Original) -> dict[str, Make]:
    """Every copy that makes sense for an original, by name."""
    rate = round(spec.rate * H264_RATE.get(spec.encoder, 1.0))

    def encode(share: float, tags: Mapping[str, str] | None = None, **how: object) -> Make:
        def make(src: Path, out: Path) -> Path:
            if tags is None:
                return converted(src, out, rate=round(rate * share), **how)  # type: ignore[arg-type]
            bare = out.with_name("bare " + out.name)
            converted(src, bare, rate=round(rate * share), **how)  # type: ignore[arg-type]
            return tagged(bare, out, dict(tags))

        return make

    found: dict[str, Make] = {
        "chat": encode(0.3, size=SMALL, fps=min(spec.fps, 30)),
        "smaller, dated": encode(0.45, DATE_TAGS, size=SMALL),
        "lower rate": encode(0.5, CONVERSION_TAGS),
        "enlarged": encode(0.85, size=LARGE),
        "enlarged more": encode(0.6, size=HUGE),
        "bars": encode(0.6, bars=(640, 270)),
        "silent": no_audio,
    }
    if spec.encoder != "libx265":
        found["squeezed hevc"] = encode(0.3, DATE_TAGS, encoder="libx265")
        found["squeezed vp9"] = encode(0.3, encoder="libvpx-vp9")
    else:
        found["compatible"] = encode(0.75)
    if spec.rate >= 1_000_000:  # these encoders cannot go as low as the rest
        found["mpeg-4"] = encode(0.9, encoder="mpeg4")
        found["mpeg-2"] = encode(1.0, encoder="mpeg2video")
    if spec.fps == 60:
        found["half the frames"] = encode(0.7, fps=30)
    else:
        found["repeated frames"] = encode(0.7, fps=60)
    if spec.tags:
        found["stripped"] = to_container
    if spec.suffix == ".mp4":
        found["trimmed"] = cut_at_keyframe
    return found


@dataclass(frozen=True)
class Made:
    """The files of one original, as the real reader sees them."""

    original: MediaMetadata
    copies: Mapping[str, MediaMetadata]
    features: Mapping[str, Mapping[str, bytes]]


def _lacks(spec: Original) -> str | None:
    return encoder_problem(spec.encoder, spec.pixel_format)


def _make(folder: Path, name: str, spec: Original) -> Made:
    """Write an original and its copies, read them, and look at those in doubt."""
    top = folder / name
    master = camera_video(top / "master.mkv", spec.source, fps=spec.fps, grain=spec.grain)
    bare = top / f"bare{spec.suffix}"
    converted(
        master,
        bare,
        rate=spec.rate,
        encoder=spec.encoder,
        pixel_format=spec.pixel_format,
        hdr=spec.hdr,
        sound="aac" if spec.suffix == ".mp4" else "pcm_s16le",
    )
    original = tagged(bare, top / "original.mp4", dict(spec.tags)) if spec.tags else bare
    missing = {n: encoder_problem(e) for n, e in _NEEDED.items()}
    files = {
        copy: make(original, top / f"{copy}{spec.suffix if copy == 'silent' else '.mp4'}")
        for copy, make in _copies(spec).items()
        if missing.get(copy) is None
    }
    reader = VideoReader()
    read = {copy: reader.read_metadata(path) for copy, path in files.items()}
    first = reader.read_metadata(original)
    # Phones and cameras do not leave ffmpeg's name in a file, which this original has.
    first = replace(first, extra={**first.extra, "encoder": None})
    group = [
        cand(n, str(path), meta=meta, media=MediaType.VIDEO)
        for n, (path, meta) in enumerate(
            [(original, first), *((files[copy], meta) for copy, meta in read.items())]
        )
    ]
    names = ["original", *files]
    seen = {names[c.id]: look_at_detail(c.record.path) for c in needs_a_look(group)}
    return Made(first, read, seen)


_NEEDED = {"squeezed hevc": "libx265", "squeezed vp9": "libvpx-vp9"}


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Made]:
    """Every original this ffmpeg can write, with its copies."""
    ffmpeg.configure()
    folder = tmp_path_factory.mktemp("keeper-video")
    able = {name: spec for name, spec in ORIGINALS.items() if _lacks(spec) is None}
    with ThreadPoolExecutor(4) as pool:
        waiting = {name: pool.submit(_make, folder, name, spec) for name, spec in able.items()}
        return {name: future.result() for name, future in waiting.items()}


def _real_groups(made: Mapping[str, Made], count: int, seed: int) -> list[PlantedGroup]:
    """Groups of an original and one to four of its copies, each file in a random place."""
    rng = random.Random(seed)
    groups = []
    for number in range(count):
        source = sorted(made)[number % len(made)]
        files = made[source]
        names = ["original", *rng.sample(sorted(files.copies), rng.randint(1, 4))]
        rng.shuffle(names)
        candidates: list[Candidate] = []
        for file_id, name in enumerate(names, start=1):
            meta = files.original if name == "original" else files.copies[name]
            found = place(file_id, meta, rng, original=name == "original")
            candidates.append(replace(found, features=files.features.get(name, {})))
        copies = {i: name for i, name in enumerate(names, start=1) if name != "original"}
        best = names.index("original") + 1
        groups.append(PlantedGroup(source, tuple(candidates), best, copies))
    return groups


def _share(name: str, groups: list[PlantedGroup]) -> float:
    lost = lost_groups(ENGINE, groups)
    share = 1 - len(lost) / len(groups)
    print(f"\n{name}: {share:.4f} of {len(groups)} groups")
    for each in lost:
        print(f"  lost: {each}")
    return share


@pytest.mark.ffmpeg
@pytest.mark.slow
@requires_ffmpeg
def test_the_original_is_kept_among_real_files(made: dict[str, Made]) -> None:
    for name, spec in ORIGINALS.items():
        if name not in made:
            print(f"left out: {name} ({_lacks(spec)})")
    assert len(made) >= 6
    share = _share("real files", _real_groups(made, 160, seed=81))
    assert share >= FLOORS["files"]


@pytest.fixture(scope="module")
def synthetic() -> list[PlantedGroup]:
    return planted_groups(1200, seed=81)


def test_the_original_is_kept_in_synthetic_groups(synthetic: list[PlantedGroup]) -> None:
    assert _share("synthetic", synthetic) >= FLOORS["synthetic"]


def test_the_metadata_alone_is_nearly_enough(synthetic: list[PlantedGroup]) -> None:
    share = _share("synthetic, metadata only", metadata_only(synthetic))
    assert share >= FLOORS["synthetic_metadata_only"]


def test_the_known_gaps_are_measured() -> None:
    """Printed, not judged: copies that look better than the original to every number."""
    rng = random.Random(81)
    for name in GAPS:
        source = "drone 4k30, no sound" if name.startswith("music") else None
        groups = [planted_group(rng, [name], source) for _ in range(200)]
        lost = lost_groups(ENGINE, groups)
        print(f"\n{name}: {1 - len(lost) / len(groups):.3f} of {len(groups)} groups")
