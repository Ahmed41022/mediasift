"""Looking at frames for real detail: the measure, what is looked at, and what it decides."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import Choice, FileRecord, MatchGroup, MatchKind, MatchMember
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.jobs.context import JobContext
from mediasift.keeper import default_engine, ensure_detail_features
from mediasift.keeper.video_rules import (
    DETAIL_SCALES,
    decode_detail,
    encode_detail,
    look_at_detail,
    measure_detail,
)
from mediasift.match.decisions import suggest_keepers
from mediasift.organize.metadata import ensure_metadata
from mediasift.readers.video import VideoReader
from tests.match.library import Library
from tests.media.images import scene
from tests.media.video import camera_video, converted, requires_ffmpeg

SIZE = (960, 540)


def detail_at(image: Image.Image, scale: float) -> float:
    found = measure_detail(image)
    assert found is not None
    return found[DETAIL_SCALES.index(scale)]


def grainy(seed: int, size: tuple[int, int]) -> Image.Image:
    """A scene with the fine grain of a camera."""
    grain = np.random.default_rng(seed).normal(0, 15, (size[1], size[0], 1))
    pixels = np.asarray(scene(seed, size), dtype=np.float64) + grain
    return Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8))


@pytest.mark.parametrize(
    "resample", [Image.Resampling.BILINEAR, Image.Resampling.BICUBIC, Image.Resampling.LANCZOS]
)
@pytest.mark.parametrize("scale", [1 / 3, 1 / 2, 2 / 3])
def test_an_enlarged_picture_shows_nothing_finer(scale: float, resample: Image.Resampling) -> None:
    for seed in (1, 2):
        real = grainy(seed, SIZE)
        small = real.resize((round(SIZE[0] * scale), round(SIZE[1] * scale)))
        assert detail_at(real, scale) > 0.6
        assert detail_at(small.resize(SIZE, resample), scale) < 0.5


def test_flat_and_tiny_frames_are_not_judged() -> None:
    assert measure_detail(Image.new("RGB", SIZE, "navy")) is None
    assert measure_detail(grainy(1, (24, 24))) is None


def test_a_damaged_value_is_unknown() -> None:
    values = tuple(float(n) for n in range(len(DETAIL_SCALES)))
    assert decode_detail(encode_detail(values)) == values
    for value in (None, b"", b"12345678", encode_detail([float("nan")] * len(DETAIL_SCALES))):
        assert decode_detail(value) is None


# --------------------------------------------------------------------------- in a library


@dataclass(frozen=True)
class Shelf:
    lib: Library
    records: dict[str, FileRecord]

    def group(self, *names: str) -> list[int]:
        return [self.records[name].id for name in names]

    def keeper(self, *names: str) -> str:
        """The file suggested to keep in a group of these."""
        members = tuple(MatchMember(i, 0.0, {"by": "picture"}) for i in self.group(*names))
        kind = MatchKind.SIMILAR_VIDEO
        MatchesRepo(self.lib.db).replace_run(
            kind, [MatchGroup(kind, members)], matcher="test", matcher_version=1
        )
        suggest_keepers(self.lib.db, kind, JobContext(), engine=default_engine(kind))
        group = next(MatchesRepo(self.lib.db).iter_groups(kind))
        kept = [
            file_id
            for file_id, decision in MatchesRepo(self.lib.db).decisions(group.id).items()
            if decision.choice is Choice.KEEP
        ]
        assert len(kept) == 1
        return next(name for name, record in self.records.items() if record.id == kept[0])


@pytest.fixture(scope="module")
def shelf(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Shelf]:
    """A video squeezed for the web, the same enlarged, and a recorded screen with its copy."""
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("detail")
    videos = base / "videos"
    film = camera_video(base / "film.mkv", "testsrc2", grain=4)
    screen = camera_video(base / "screen.mkv", "testsrc2", grain=0)
    web = converted(film, videos / "web.mp4", rate=300_000)
    converted(web, videos / "enlarged.mp4", rate=280_000, size=(960, 540))
    converted(screen, videos / "screen.mp4", rate=200_000)
    converted(screen, videos / "screen small.mp4", rate=500_000, size=(240, 136))
    converted(film, videos / "rich.mp4", rate=2_000_000)
    with Database.open(base / "library") as db:
        lib = Library(db)
        records = lib.index(lib.add_root(videos))
        assert ensure_metadata(db, JobContext(), [VideoReader()]) == 5
        yield Shelf(lib, records)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_only_files_in_doubt_are_looked_at_and_only_once(shelf: Shelf) -> None:
    db = shelf.lib.db
    plain = [shelf.group("web.mp4", "rich.mp4")]
    assert ensure_detail_features(db, JobContext(), plain).computed == 0

    assert shelf.keeper("web.mp4", "enlarged.mp4") == "enlarged.mp4"  # nobody looked yet
    doubtful = [
        shelf.group("web.mp4", "enlarged.mp4"),
        shelf.group("screen.mp4", "screen small.mp4"),
    ]
    assert ensure_detail_features(db, JobContext(), doubtful).computed == 2
    assert ensure_detail_features(db, JobContext(), doubtful).computed == 0
    assert shelf.keeper("web.mp4", "enlarged.mp4") == "web.mp4"
    assert shelf.keeper("screen.mp4", "screen small.mp4") == "screen.mp4"


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_black_or_broken_video_is_looked_at_once_and_stays_unknown(tmp_path: Path) -> None:
    black = camera_video(tmp_path / "black.mkv", "color=black", grain=0)
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video" * 100)
    for path in (black, broken):
        (value,) = look_at_detail(path).values()
        assert decode_detail(value) is None
    with pytest.raises(ReaderError):  # it may come back
        look_at_detail(tmp_path / "gone.mp4")


def test_without_ffmpeg_nothing_is_looked_at(tmp_path: Path) -> None:
    ffmpeg.configure(str(tmp_path / "nowhere"), str(tmp_path / "nowhere"))
    try:
        with Database.open(tmp_path / "library") as db:
            assert ensure_detail_features(db, JobContext(), [[1, 2]]).computed == 0
    finally:
        ffmpeg.configure()
