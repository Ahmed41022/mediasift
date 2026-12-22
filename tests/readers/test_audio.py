"""The sound reader on generated files of every extension, and its place in a library."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

import pytest
from PIL import Image

from mediasift import api
from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import AUDIO_EXTENSIONS, MediaMetadata
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.readers.audio import NO_PICTURE, AudioReader
from mediasift.readers.registry import default_readers
from tests.media.audio import (
    encode,
    encoder_for,
    encoders,
    requires_ffmpeg,
    retag,
    sound_video,
    tone,
    with_cover,
    write_wav,
)
from tests.media.ffmpeg_util import run_ffmpeg

F = TypeVar("F", bound=Callable[..., None])


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


ARABIC = {"title": "زهرة المدائن", "artist": "فيروز", "album": "القدس في البال"}
ENGLISH = {"title": "Blue Train", "artist": "John Coltrane", "album": "Blue Train"}
MORE = {
    "track": "3/12",
    "disc": "1/2",
    "album_artist": "Various",
    "genre": "Jazz",
    "date": "1958-01-05",
    "composer": "Rahbani",
    "compilation": "1",
}
# What each format can hold through ffmpeg. WAV's own tags are few; ffmpeg reads none
# from a 3GP file, and raw AMR has none.
_FEW = ("title", "artist", "album", "track", "genre", "date")
_ALL = (*ENGLISH, *MORE)
FIELDS = dict.fromkeys(AUDIO_EXTENSIONS, _ALL) | {".wav": _FEW, ".amr": (), ".3ga": ()}
CODECS = {
    ".mp3": "mp3",
    ".flac": "flac",
    ".m4a": "aac",
    ".m4b": "aac",
    ".aac": "aac",
    ".ogg": "vorbis",
    ".oga": "flac",
    ".opus": "opus",
    ".wav": "pcm_s16le",
    ".wma": "wmav2",
    ".amr": "amr_nb",
    ".aif": "pcm_s16be",
    ".aiff": "pcm_s16be",
    ".mka": "vorbis",
    ".wv": "wavpack",
    ".3ga": "aac",
}
LOSSLESS = {".flac", ".oga", ".wav", ".aif", ".aiff", ".wv"}
# ffmpeg's name of the container; every other extension is its own.
CONTAINERS = {
    ".m4a": "mov",
    ".m4b": "mov",
    ".3ga": "mov",
    ".mka": "matroska",
    ".ogg": "ogg",
    ".oga": "ogg",
    ".opus": "ogg",
    ".wma": "asf",
    ".aif": "aiff",
}


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


@pytest.fixture
def reader() -> AudioReader:
    return AudioReader()


@pytest.fixture(scope="module")
def wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_wav(tmp_path_factory.mktemp("sound") / "src.wav", tone(duration=1.0))


@dataclass(frozen=True)
class Made:
    plain: Path
    arabic: Path
    english: Path


@pytest.fixture(scope="module")
def made(wav: Path, tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Made]:
    """The three files of an extension, generated once."""
    folder = tmp_path_factory.mktemp("formats")
    done: dict[str, Made] = {}

    def make(suffix: str) -> Made:
        encoder = encoder_for(suffix)
        if encoder is None or encoder not in encoders():
            pytest.skip(f"this ffmpeg has no encoder for {suffix}")
        if suffix not in done:
            plain = encode(wav, folder / f"plain{suffix}")
            tagged = [plain, plain]
            if FIELDS[suffix]:
                tagged = [
                    retag(plain, folder / f"{name}{suffix}", tags | MORE)
                    for name, tags in (("arabic", ARABIC), ("english", ENGLISH))
                ]
            done[suffix] = Made(plain, *tagged)
        return done[suffix]

    return make


def kind_of(call: Callable[[], object]) -> str:
    with pytest.raises(ReaderError) as caught:
        call()
    return caught.value.kind


def tags_of(meta: MediaMetadata) -> dict[str, object]:
    own = {"title": meta.title, "artist": meta.artist, "album": meta.album, "track": meta.track}
    found = {name: value for name, value in own.items() if value is not None}
    return found | {name: meta.extra[name] for name in MORE if name in meta.extra}


# --------------------------------------------------------------------------- every format


@needs_ffmpeg
@pytest.mark.parametrize("suffix", sorted(AUDIO_EXTENSIONS))
def test_every_extension_with_and_without_tags(
    made: Callable[[str], Made], reader: AudioReader, suffix: str
) -> None:
    files = made(suffix)
    plain = reader.read_metadata(files.plain)
    assert tags_of(plain) == {}
    assert plain.codec == CODECS[suffix]
    assert plain.duration_ms == pytest.approx(1000, abs=150)
    assert plain.bitrate is not None and plain.bitrate > 4000
    assert (plain.width, plain.height, plain.taken_at, plain.taken_source) == (None,) * 4
    rate, expected_rate = plain.extra["sample_rate"], {".amr": 8000, ".opus": 48000}
    assert rate == expected_rate.get(suffix, 22050)
    assert plain.extra["channels"] == 1
    assert plain.extra["lossless"] is (suffix in LOSSLESS)
    assert plain.extra["has_cover"] is False
    assert plain.extra["container"] == CONTAINERS.get(suffix, suffix[1:])
    for path, names in ((files.arabic, ARABIC), (files.english, ENGLISH)):
        expected: dict[str, object] = {
            name: value for name, value in (names | MORE).items() if name in FIELDS[suffix]
        }
        if "compilation" in expected:
            expected["compilation"] = True
        meta = reader.read_metadata(path)
        assert tags_of(meta) == expected
        assert meta.taken_at is None, "a release date is not when the file was made"


@needs_ffmpeg
def test_lossless_is_told_by_the_codec_not_the_name(wav: Path, reader: AudioReader) -> None:
    alac = run_ffmpeg(["-i", str(wav), "-c:a", "alac"], wav.parent / "lossless.m4a")
    law = run_ffmpeg(["-i", str(wav), "-c:a", "pcm_mulaw"], wav.parent / "phone.wav")
    assert reader.read_metadata(alac).extra["lossless"] is True
    assert reader.read_metadata(law).extra["lossless"] is False


@needs_ffmpeg
def test_blank_and_control_characters_in_tags(
    wav: Path, reader: AudioReader, tmp_path: Path
) -> None:
    tags = {"title": "  \t ", "artist": "A\x01\x1fB\nC ", "album": "A;B / C"}
    flac = encode(wav, tmp_path / "plain.flac")
    meta = reader.read_metadata(retag(flac, tmp_path / "odd.flac", tags))
    assert (meta.title, meta.artist, meta.album) == (None, "AB C", "A;B / C")


@needs_ffmpeg
def test_old_arabic_tags_are_returned_as_written(
    wav: Path, reader: AudioReader, tmp_path: Path
) -> None:
    mojibake = "فيروز".encode("cp1256").decode("latin-1")
    flac = encode(wav, tmp_path / "plain.flac")
    old = retag(flac, tmp_path / "old.flac", {"artist": mojibake})
    assert reader.read_metadata(old).artist == mojibake


# --------------------------------------------------------------------------- recordings


@needs_ffmpeg
def test_only_a_recording_is_dated_by_its_creation_time(
    wav: Path, reader: AudioReader, tmp_path: Path
) -> None:
    stamp = {"creation_time": "2024-06-01T12:34:56Z", "date": "1969"}
    memo = reader.read_metadata(
        retag(encode(wav, tmp_path / "a.m4a"), tmp_path / "memo.m4a", stamp | {"title": "Memo"})
    )
    assert memo.taken_at == datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)
    assert memo.taken_source == "container" and memo.extra["date"] == "1969"
    for name, tag in (("artist", "Fairuz"), ("album", "Songs"), ("track", "1")):
        song = retag(tmp_path / "a.m4a", tmp_path / f"{name}.m4a", stamp | {name: tag})
        assert reader.read_metadata(song).taken_at is None, name
    wma = retag(encode(wav, tmp_path / "a.wma"), tmp_path / "b.wma", stamp)
    assert reader.read_metadata(wma).taken_at is None


# --------------------------------------------------------------------------- broken and foreign


@needs_ffmpeg
def test_files_that_are_not_sound(wav: Path, reader: AudioReader, tmp_path: Path) -> None:
    text = tmp_path / "text.mp3"
    text.write_text("this is not a song\n" * 50, encoding="utf-8")
    empty = tmp_path / "empty.mp3"
    empty.write_bytes(b"")
    film = tmp_path / "film.mp3"
    film.write_bytes(sound_video(wav, tmp_path / "film.mp4").read_bytes())
    mute = tmp_path / "mute.m4a"
    run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=64x48:rate=5:duration=1"], mute)
    assert kind_of(lambda: reader.read_metadata(text)) == "corrupt"
    assert kind_of(lambda: reader.read_metadata(empty)) == "empty"
    assert kind_of(lambda: reader.read_metadata(film)) == "unsupported"
    assert kind_of(lambda: reader.read_metadata(mute)) == "corrupt"
    assert kind_of(lambda: reader.read_metadata(tmp_path / "gone.mp3")) == "io"


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mp3", ".flac", ".m4a", ".ogg", ".wav", ".wma", ".wv"])
def test_a_cut_file_is_read_or_refused_cleanly(
    made: Callable[[str], Made], reader: AudioReader, tmp_path: Path, suffix: str
) -> None:
    data = made(suffix).plain.read_bytes()
    for size in (len(data) // 2, 40):
        cut = tmp_path / f"cut{size}{suffix}"
        cut.write_bytes(data[:size])
        try:
            assert reader.read_metadata(cut).codec
        except ReaderError as exc:
            assert exc.kind == "corrupt"
    if suffix == ".m4a":  # its index is at the end
        assert kind_of(lambda: reader.read_metadata(cut)) == "corrupt"


@needs_ffmpeg
def test_a_playlist_under_a_sound_name_is_not_followed(
    wav: Path, reader: AudioReader, tmp_path: Path
) -> None:
    trap = tmp_path / "trap.ape"
    trap.write_text(f"ffconcat version 1.0\nfile '{wav.as_posix()}'\n", encoding="utf-8")
    assert kind_of(lambda: reader.read_metadata(trap)) == "corrupt"


def test_without_ffmpeg(tmp_path: Path, reader: AudioReader) -> None:
    ffmpeg.configure(str(tmp_path / "ffmpeg.exe"), str(tmp_path / "ffprobe.exe"))
    song = tmp_path / "a.mp3"
    song.write_bytes(b"x")
    assert reader.available() is False
    assert kind_of(lambda: reader.read_metadata(song)) == "unavailable"
    assert kind_of(lambda: api.load_image(song)) == "unavailable"


# --------------------------------------------------------------------------- covers


@pytest.fixture(scope="module")
def cover(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A 40x20 red JPEG that EXIF says to show turned: upright it is 20x40."""
    path = tmp_path_factory.mktemp("cover") / "cover.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (40, 20), (220, 20, 20)).save(path, exif=exif)
    return path


@needs_ffmpeg
@pytest.mark.parametrize(
    "suffix", [".mp3", ".flac", ".m4a", ".m4b", ".ogg", ".opus", ".mka", ".aiff"]
)
def test_the_cover_is_the_picture(
    made: Callable[[str], Made], cover: Path, reader: AudioReader, tmp_path: Path, suffix: str
) -> None:
    files = made(suffix)
    song = with_cover(files.plain, cover, tmp_path / f"covered{suffix}")
    meta = reader.read_metadata(song)
    assert meta.extra["has_cover"] is True and meta.title is None
    picture = reader.load_image(song, 512)
    assert (picture.mode, picture.size) == ("RGB", (20, 40))
    red, green, _blue = picture.getpixel((10, 20))  # type: ignore[misc]
    assert red > 180 and green < 80
    assert reader.load_image(song, 10).size == (5, 10)


@needs_ffmpeg
def test_nothing_to_show(made: Callable[[str], Made], reader: AudioReader) -> None:
    plain = made(".mp3").plain
    assert kind_of(lambda: reader.load_image(plain, 64)) == NO_PICTURE
    assert kind_of(lambda: api.load_image(plain)) == NO_PICTURE


@needs_ffmpeg
def test_cover_limits_and_damage(
    made: Callable[[str], Made],
    cover: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    song = with_cover(made(".mp3").plain, cover, tmp_path / "c.mp3")
    assert kind_of(lambda: AudioReader(max_pixels=799).load_image(song, 64)) == "too_large"
    assert AudioReader(max_pixels=800).load_image(song, 64).size == (20, 40)
    # Damaged bytes, and a format Pillow would hand to another program.
    for data in (b"not a picture", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 9 9\n"):
        monkeypatch.setattr(ffmpeg, "attached_picture", lambda *a, _data=data, **k: _data)
        assert kind_of(lambda: AudioReader().load_image(song, 64)) == NO_PICTURE


# --------------------------------------------------------------------------- in a library


@needs_ffmpeg
def test_a_library_keeps_the_tags_and_never_dates_music_by_release(
    made: Callable[[str], Made], tmp_path: Path
) -> None:
    folder = tmp_path / "music"
    folder.mkdir()
    song = folder / "song.mp3"
    song.write_bytes(made(".mp3").arabic.read_bytes())
    fake = folder / "fake.flac"
    fake.write_bytes(b"not sound at all")
    with api.Library.open(tmp_path / "library") as library:
        library.add_root(folder)
        library.scan()
        dates = library.file_dates([song, fake])
    assert [d.date_source for d in dates] == ["modified", "modified"]
    with Database.open(tmp_path / "library") as db:
        files = FilesRepo(db)
        assert not list(MetadataRepo(db).iter_lacking("audio", 1, extensions={".mp3"}))
        record = next(iter(files.iter_where("f.ext = :ext", {"ext": ".mp3"})))
        stored = MetadataRepo(db).get(record.id)
    assert stored is not None
    assert (stored.artist, stored.title, stored.track) == ("فيروز", ARABIC["title"], "3/12")
    assert stored.extra["album_artist"] == "Various" and stored.extra["date"] == "1958-01-05"


def test_reader_identity() -> None:
    reader = AudioReader()
    assert (reader.name, reader.version) == ("audio", 1)
    assert reader.extensions == AUDIO_EXTENSIONS
    assert [r.name for r in default_readers()][-1] == "audio"
    with pytest.raises(ValueError, match="max_side"):
        reader.load_image(Path("a.mp3"), 0)
