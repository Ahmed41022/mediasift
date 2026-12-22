"""Writing a copy with new tags, and what two files are compared by: hashes and chapters."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled, ReaderError
from tests.media.audio import encode, melody, retag, write_wav
from tests.media.ffmpeg_util import requires_ffmpeg

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@pytest.fixture(autouse=True)
def _tools_on_path() -> None:
    ffmpeg.configure()


@pytest.fixture(scope="module")
def song(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("copy")
    plain = encode(write_wav(folder / "a.wav", melody(3, 1.5)), folder / "a.mp3")
    return retag(plain, folder / "song.mp3", {"title": "Old", "artist": "Someone"})


def empty(path: Path) -> Path:
    path.write_bytes(b"")
    return path


def test_the_copy_has_the_new_tags_and_the_same_sound(song: Path, tmp_path: Path) -> None:
    before = song.read_bytes()
    out = empty(tmp_path / "-out 100%d.tmp")  # the name says nothing about the format
    ffmpeg.write_tagged_copy(song, out, "mp3", {"title": "=New; é", "artist": None})
    probe = ffmpeg.probe(out)
    assert probe.container_tags == {"title": "=New; é"}
    assert ffmpeg.stream_hashes(out) == ffmpeg.stream_hashes(song)
    assert song.read_bytes() == before


@pytest.mark.parametrize("version", [3, 4])
def test_mp3_options(song: Path, tmp_path: Path, version: int) -> None:
    out = empty(tmp_path / "out")
    options = ffmpeg.TagOptions(id3_version=version, id3v1=version == 3, vbr_header=version == 4)
    ffmpeg.write_tagged_copy(song, out, "mp3", {}, options)
    data = out.read_bytes()
    assert data[:4] == b"ID3" + bytes([version])
    assert (data[-128:-125] == b"TAG") == (version == 3)
    assert (b"Info" in data or b"Xing" in data) == (version == 4)


def test_only_a_new_empty_file_is_written_to(song: Path, tmp_path: Path) -> None:
    """The one place where ffmpeg writes: a mistake of the caller must not cost a file."""
    full = tmp_path / "full"
    full.write_bytes(b"precious")
    linked = empty(tmp_path / "linked")
    os.link(linked, tmp_path / "other name")
    for output in (full, linked, tmp_path, tmp_path / "missing", song):
        with pytest.raises(ReaderError) as caught:
            ffmpeg.write_tagged_copy(song, output, "mp3", {"title": "New"})
        assert caught.value.kind == "write", output
    assert full.read_bytes() == b"precious" and linked.read_bytes() == b""
    assert not (tmp_path / "missing").exists()


def test_a_cancelled_copy_and_bad_arguments(song: Path, tmp_path: Path) -> None:
    out = empty(tmp_path / "out")
    with pytest.raises(JobCancelled):
        ffmpeg.write_tagged_copy(song, out, "mp3", {}, cancelled=lambda: True)
    for tags in ({"a=b": "x"}, {"": "x"}, {"title": "a\0b"}):
        with pytest.raises(ValueError, match="not a tag"):
            ffmpeg.write_tagged_copy(song, empty(out), "mp3", tags)
    with pytest.raises(ValueError, match="ID3v2"):
        ffmpeg.write_tagged_copy(song, out, "mp3", {}, ffmpeg.TagOptions(id3_version=2))
    with pytest.raises(ValueError, match="brand"):
        ffmpeg.write_tagged_copy(song, out, "mp4", {}, ffmpeg.TagOptions(brand="-i x"))


def test_a_file_the_container_cannot_hold_is_a_write_error(song: Path, tmp_path: Path) -> None:
    with pytest.raises(ReaderError) as caught:
        ffmpeg.write_tagged_copy(song, empty(tmp_path / "out"), "flac", {})
    assert caught.value.kind == "write"


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        (f"av_interleaved_write_frame(): {os.strerror(errno.ENOSPC)}", "disk_full"),
        ("Error writing trailer: No space left on device\nConversion failed!", "disk_full"),
        ("Invalid argument", "write"),
        ("", "write"),
    ],
)
def test_a_full_disk_is_told_apart(message: str, kind: str) -> None:
    assert ffmpeg._write_failure(1, message).kind == kind


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs a device that is always full")
def test_ffmpeg_reports_a_full_disk_as_expected(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ffmpeg, "_empty_output", lambda path: path)
    with pytest.raises(ReaderError) as caught:
        ffmpeg.write_tagged_copy(song, Path("/dev/full"), "mp3", {})
    assert caught.value.kind == "disk_full"


def test_hashes_tell_sounds_apart_and_refuse_what_has_none(song: Path, tmp_path: Path) -> None:
    other = encode(write_wav(tmp_path / "b.wav", melody(4, 1.5)), tmp_path / "b.mp3")
    [(kind, digest)] = ffmpeg.stream_hashes(song)
    assert kind == "a" and len(digest) == 64
    assert ffmpeg.stream_hashes(other) != ffmpeg.stream_hashes(song)
    noise = tmp_path / "noise.mp3"
    noise.write_bytes(b"\0" * 5000)
    with pytest.raises(ReaderError):
        ffmpeg.stream_hashes(noise)


def test_chapters_of_a_file_without_any(song: Path) -> None:
    assert ffmpeg.chapters(song) == ()


SOUND, COVER = "ab" * 32, "cd" * 32


@pytest.mark.parametrize(
    "answer",
    [
        f"0,a,SHA256={SOUND}\n1,v,SHA256={COVER}\n",
        f"0,a,SHA256={SOUND}\r\n1,v,SHA256={COVER}\r\n",
        "#software: Lavf63.1.100\n#extradata 0,                              34, "
        + "ef" * 32
        + "\n"
        "#tb 0: 1/44100\n#media_type 0: audio\n#codec_id 0: flac\n#sample_rate 0: 44100\n"
        "#channel_layout_name 0: mono\n#tb 1: 1/90000\n#media_type 1: video\n#codec_id 1: png\n"
        "#dimensions 1: 32x32\n#sar 1: 0/1\n#stream#, size, hash\n"
        f"0,       10871, {SOUND}\n1,          81, {COVER}, S=1,       12, {SOUND}\n",
    ],
    ids=["older ffmpeg", "with Windows line ends", "ffmpeg 9"],
)
def test_the_hashes_of_old_and_new_ffmpeg_are_read(answer: str) -> None:
    assert ffmpeg._listed_hashes(answer) == (("a", SOUND), ("v", COVER))
