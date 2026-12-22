"""The video reader on generated videos, and what registering it changes around it."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

import pytest

from mediasift import api
from mediasift.core import ffmpeg
from mediasift.core.config import Settings, ToolSettings
from mediasift.core.errors import ReaderError
from mediasift.core.types import FileRecord, FileSignature, MediaMetadata, MediaType
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo
from mediasift.hashing.store import issue_for
from mediasift.jobs.context import JobContext
from mediasift.organize.metadata import ensure_metadata
from mediasift.readers.registry import reader_for
from mediasift.readers.video import VideoReader, poster_time
from tests.media.video import (
    audio_only,
    converted,
    encoder_problem,
    irregular_frame_rate,
    make_video,
    no_audio,
    requires_ffmpeg,
    rotated,
    tagged,
    transposed,
    truncated_video,
)

F = TypeVar("F", bound=Callable[..., None])


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


TAKEN = datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)
LIVE_TAGS = {
    "creation_time": "2024-06-01T12:34:56Z",
    "com.apple.quicktime.content.identifier": "5D3C7A0E-1B2C-4D5E-8F90-ABCDEF012345",
    "com.apple.quicktime.make": "Apple",
    "com.apple.quicktime.model": "iPhone 15 Pro",
    "com.apple.quicktime.location.ISO6709": "+30.0444+031.2357+020.000/",
    "com.apple.quicktime.creationdate": "2024-06-01T15:34:56+0300",
}


@dataclass(frozen=True)
class Media:
    src: Path
    rotated: Path
    turned: Path
    vfr: Path
    silent: Path
    sound: Path
    cut: Path
    live: Path
    zero_date: Path


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Media:
    folder = tmp_path_factory.mktemp("videos")
    src = make_video(folder / "src.mp4", duration=2.0)
    return Media(
        src=src,
        rotated=rotated(src, folder / "rotated.mp4", 90),
        turned=transposed(src, folder / "turned.mp4", "cclock"),
        vfr=irregular_frame_rate(src, folder / "vfr.mp4"),
        silent=no_audio(src, folder / "silent.mp4"),
        sound=audio_only(src, folder / "sound.mp4"),
        cut=truncated_video(src, folder / "cut.mp4"),
        live=tagged(src, folder / "IMG_0042.MOV", LIVE_TAGS),
        zero_date=tagged(src, folder / "zero.mp4", {"creation_time": "1970-01-01T00:00:00Z"}),
    )


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


@pytest.fixture
def reader() -> VideoReader:
    return VideoReader()


def kind_of(call: object) -> str:
    assert callable(call)
    with pytest.raises(ReaderError) as caught:
        call()
    return caught.value.kind


# --------------------------------------------------------------------------- metadata


@needs_ffmpeg
def test_metadata_of_a_plain_video(media: Media, reader: VideoReader) -> None:
    meta = reader.read_metadata(media.src)
    assert (meta.width, meta.height, meta.orientation, meta.codec) == (160, 120, None, "h264")
    assert meta.duration_ms == pytest.approx(2000, abs=100)
    assert meta.bitrate is not None and meta.bitrate > 10_000
    assert (meta.taken_at, meta.taken_source, meta.camera_make, meta.gps_lat) == (
        None,
        None,
        None,
        None,
    )
    extra = dict(meta.extra)
    encoder = extra.pop("encoder")  # which tags ffmpeg writes differs between versions
    assert encoder is None or "Lav" in encoder
    video_rate = extra.pop("video_bitrate")
    assert 10_000 < video_rate < meta.bitrate
    assert extra == {
        "rotation": 0,
        "fps": 15.0,
        "vfr": False,
        "has_audio": True,
        "audio_codec": "aac",
        "container": "mov",
        "bit_depth": 8,
        "hdr": None,
    }


@needs_ffmpeg
def test_colour_depth_and_hdr(media: Media, reader: VideoReader, tmp_path: Path) -> None:
    if problem := encoder_problem("libx265", "yuv420p10le"):
        pytest.skip(problem)
    deep = converted(
        media.src,
        tmp_path / "hdr.mp4",
        encoder="libx265",
        pixel_format="yuv420p10le",
        hdr=True,
    )
    extra = reader.read_metadata(deep).extra
    assert (extra["bit_depth"], extra["hdr"]) == (10, True)


@needs_ffmpeg
def test_metadata_read_by_an_earlier_version_is_read_again(media: Media, tmp_path: Path) -> None:
    """A library from before the reader stored the picture's own rate gets it on its next use."""
    folder = tmp_path / "videos"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(media.src.read_bytes())
    with Database.open(tmp_path / "library") as db:
        root = RootsRepo(db).add(folder)
        stat = (folder / "a.mp4").stat()
        sig = FileSignature(stat.st_size, stat.st_mtime_ns)
        files = FilesRepo(db)
        files.upsert_many(
            [FoundFile(root.id, "a.mp4", MediaType.VIDEO, sig)], ScansRepo(db).start()
        )
        record = files.find_by_paths(root.id, ["a.mp4"])["a.mp4"]
        repo = MetadataRepo(db)
        old = MediaMetadata(width=160, height=120, codec="h264", extra={"fps": 15.0})
        repo.put_many([MetadataValue(record.id, "video", 1, old, sig.size, sig.mtime_ns)])
        assert repo.get(record.id) == old  # still used until then

        assert ensure_metadata(db, JobContext(), [VideoReader()]) == 1
        again = repo.get(record.id)
        assert again is not None and again.extra["video_bitrate"] > 10_000
        assert ensure_metadata(db, JobContext(), [VideoReader()]) == 0


@needs_ffmpeg
def test_a_rotated_video_is_measured_as_shown(media: Media, reader: VideoReader) -> None:
    meta = reader.read_metadata(media.rotated)
    assert (meta.width, meta.height, meta.orientation) == (120, 160, None)
    assert meta.extra["rotation"] == 270


@needs_ffmpeg
def test_a_live_photo_video(media: Media, reader: VideoReader) -> None:
    meta = reader.read_metadata(media.live)
    written = ffmpeg.probe(media.live).tags.get("creation_time")  # ffmpeg versions differ
    assert meta.taken_at == TAKEN and meta.taken_at.tzinfo is UTC, repr(written)
    assert meta.taken_source == "container"
    assert (meta.camera_make, meta.camera_model) == ("Apple", "iPhone 15 Pro")
    assert (meta.gps_lat, meta.gps_lon) == pytest.approx((30.0444, 31.2357))
    assert meta.extra["content_identifier"] == LIVE_TAGS["com.apple.quicktime.content.identifier"]
    assert meta.extra["container"] == "mov"


@needs_ffmpeg
def test_a_cameras_zero_date_is_no_date(media: Media, reader: VideoReader) -> None:
    meta = reader.read_metadata(media.zero_date)
    assert (meta.taken_at, meta.taken_source) == (None, None)


@needs_ffmpeg
def test_frame_rate_and_audio_facts(media: Media, reader: VideoReader) -> None:
    vfr = reader.read_metadata(media.vfr)
    assert vfr.extra["vfr"] is True and vfr.extra["fps"] < 13
    assert vfr.extra["has_audio"] is False and vfr.extra["audio_codec"] is None
    silent = reader.read_metadata(media.silent)
    assert silent.extra["has_audio"] is False and silent.extra["vfr"] is False


@needs_ffmpeg
def test_metadata_is_stored_and_read_back(
    media: Media, reader: VideoReader, tmp_path: Path
) -> None:
    meta = reader.read_metadata(media.live)
    json.dumps(dict(meta.extra), allow_nan=False)  # JSON values only
    with Database.open(tmp_path / "library") as db:
        root = RootsRepo(db).add(media.live.parent)
        sig = FileSignature(media.live.stat().st_size, media.live.stat().st_mtime_ns)
        files = FilesRepo(db)
        files.upsert_many(
            [FoundFile(root.id, media.live.name, MediaType.VIDEO, sig)], (ScansRepo(db).start())
        )
        record = files.find_by_paths(root.id, [media.live.name])[media.live.name]
        repo = MetadataRepo(db)
        repo.put_many(
            [MetadataValue(record.id, reader.name, reader.version, meta, sig.size, sig.mtime_ns)]
        )
        again = repo.get(record.id)
    assert again == meta
    assert again is not None and again.duration_ms == meta.duration_ms and again.bitrate


# --------------------------------------------------------------------------- pictures


@needs_ffmpeg
def test_the_poster_frame(media: Media, reader: VideoReader) -> None:
    image = reader.load_image(media.src, 64)
    assert (image.mode, image.size) == ("RGB", (64, 48))
    width, height, rgb = ffmpeg.frame_rgb(media.src, poster_time(2.0), 64)
    assert image.tobytes() == rgb and (width, height) == (64, 48)
    assert reader.load_image(media.src, 4000).size == (160, 120)


@needs_ffmpeg
def test_a_rotated_poster_is_upright(media: Media, reader: VideoReader) -> None:
    shown = reader.load_image(media.rotated, 64)
    turned = reader.load_image(media.turned, 64)
    assert shown.size == turned.size == (48, 64)
    pixels = list(zip(shown.tobytes(), turned.tobytes(), strict=True))
    assert sum(abs(a - b) for a, b in pixels) / len(pixels) < 2.0


@needs_ffmpeg
def test_api_load_image_shows_videos(media: Media) -> None:
    image = api.load_image(media.rotated, max_side=100)
    assert (image.width, image.height, len(image.rgb)) == (75, 100, 75 * 100 * 3)


def test_poster_time() -> None:
    assert poster_time(None) == 0.0
    assert poster_time(0.0) == 0.0
    assert poster_time(0.04) == pytest.approx(0.004)
    assert poster_time(20.0) == 2.0
    assert poster_time(3600.0) == 5.0


# --------------------------------------------------------------------------- broken files


@needs_ffmpeg
def test_files_that_are_not_readable_videos(
    media: Media, reader: VideoReader, tmp_path: Path
) -> None:
    noise = tmp_path / "noise.mp4"
    noise.write_bytes(bytes(range(256)) * 40)
    empty = tmp_path / "empty.mov"
    empty.touch()
    cases = {
        noise: "corrupt",
        media.cut: "corrupt",
        media.sound: "corrupt",  # audio only: not a video
        empty: "empty",
        tmp_path / "gone.mp4": "io",
    }
    for path, kind in cases.items():
        assert kind_of(lambda p=path: reader.read_metadata(p)) == kind, path.name
        assert kind_of(lambda p=path: reader.load_image(p, 64)) == kind, path.name


def test_without_ffmpeg_the_reader_is_unavailable(tmp_path: Path, reader: VideoReader) -> None:
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"\0" * 64)
    ffmpeg.configure(str(tmp_path / "nowhere" / "ffmpeg"), str(tmp_path / "nowhere" / "ffprobe"))
    assert reader.available() is False
    assert kind_of(lambda: reader.read_metadata(clip)) == "unavailable"
    assert kind_of(lambda: api.load_image(clip)) == "unavailable"


def test_without_ffmpeg_on_path(
    tmp_path: Path, reader: VideoReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    ffmpeg.configure()
    assert reader.available() is False


def test_the_library_applies_the_tool_settings(tmp_path: Path) -> None:
    nowhere = str(tmp_path / "nowhere" / "ffprobe")
    settings = Settings(tools=ToolSettings(ffmpeg="", ffprobe=nowhere))
    with api.Library.open(tmp_path / "library", settings=settings):
        found = ffmpeg.tools()
        assert found.ffprobe is None and found.problem is not None and nowhere in found.problem
    with api.Library.open(tmp_path / "library", settings=Settings()):
        assert nowhere not in (ffmpeg.tools().problem or "")  # back to PATH


def test_a_time_out_is_a_lasting_problem_of_the_file(tmp_path: Path) -> None:
    record = FileRecord(
        1, 1, tmp_path / "a.mp4", Path("a.mp4"), MediaType.VIDEO, FileSignature(1, 1)
    )
    assert issue_for(record, ReaderError("slow", kind="timeout")).permanent
    assert not issue_for(record, ReaderError("no ffmpeg", kind="unavailable")).permanent


def test_the_window_explains_a_time_out() -> None:
    pytest.importorskip("PySide6")
    from mediasift.gui import i18n
    from mediasift.gui.common import reader_problem

    assert reader_problem("timeout") == "reading the file took too long"
    i18n.set_language(i18n.ARABIC)
    try:
        assert reader_problem("timeout") == "استغرقت قراءة الملف وقتًا أطول من اللازم"
    finally:
        i18n.set_language(i18n.ENGLISH)


# --------------------------------------------------------------------------- in a library


@needs_ffmpeg
def test_organizing_dates_videos_by_their_container(media: Media, tmp_path: Path) -> None:
    """Fake videos in a library are quiet per-file problems, real ones get their date."""
    folder = tmp_path / "phone"
    folder.mkdir()
    real = folder / "clip.mov"
    real.write_bytes(media.live.read_bytes())
    fake = folder / "not a video.mp4"
    fake.write_bytes(b"this is text, not a video")
    with api.Library.open(tmp_path / "library") as library:
        library.add_root(folder)
        library.scan()
        dates = library.file_dates([real, fake])
    assert dates[0].date_source == "container"
    assert dates[0].date == datetime(2024, 6, 1, 12, 34, 56)
    assert dates[1].problem is None and dates[1].date_source == "modified"


def test_an_image_reader_still_handles_images() -> None:
    reader = reader_for("a.jpg")
    assert reader is not None and reader.name == "pillow"
    assert MediaMetadata().duration_ms is None and MediaMetadata().bitrate is None


def test_reader_identity() -> None:
    reader = VideoReader()
    assert (reader.name, reader.version) == ("video", 2)
    assert ".mp4" in reader.extensions and ".mov" in reader.extensions
    assert isinstance(reader.extensions, frozenset)
