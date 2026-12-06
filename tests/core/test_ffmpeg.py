"""The ffmpeg wrapper on generated videos: probing, sampling frames by time, audio, safety."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled, ReaderError
from mediasift.core.paths import fs_path
from tests.media.ffmpeg_util import run_ffmpeg
from tests.media.video import (
    audio_only,
    irregular_frame_rate,
    make_video,
    no_audio,
    requires_ffmpeg,
    rotated,
    transposed,
    truncated_video,
)

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]

W, H = 24, 18


@dataclass(frozen=True)
class Media:
    folder: Path
    src: Path
    rotated: Path
    turned: Path
    vfr: Path
    silent: Path
    sound: Path
    cut: Path


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Media:
    folder = tmp_path_factory.mktemp("video")
    src = make_video(folder / "src.mp4", duration=2.0)
    return Media(
        folder=folder,
        src=src,
        rotated=rotated(src, folder / "rotated.mp4", 90),
        turned=transposed(src, folder / "turned.mp4", "cclock"),
        vfr=irregular_frame_rate(src, folder / "vfr.mp4"),
        silent=no_audio(src, folder / "silent.mp4"),
        sound=audio_only(src, folder / "sound.mp4"),
        cut=truncated_video(src, folder / "cut.mp4"),
    )


@pytest.fixture(autouse=True)
def _tools_on_path() -> None:
    ffmpeg.configure()


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[bytes]]:
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        process: subprocess.Popen[bytes] = real(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", popen)
    return started


def all_ended(processes: list[subprocess.Popen[bytes]]) -> bool:
    return bool(processes) and all(p.poll() is not None for p in processes)


def gray(path: Path, **window: Any) -> list[ffmpeg.Frame]:
    return list(ffmpeg.frames(path, rate=5, width=W, height=H, **window))


def difference(a: bytes, b: bytes) -> float:
    assert len(a) == len(b)
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def kind_of(call: Any) -> str:
    with pytest.raises(ReaderError) as caught:
        call()
    return caught.value.kind


# --------------------------------------------------------------------------- probing


def test_probe_reads_the_container_and_streams(media: Media) -> None:
    info = ffmpeg.probe(media.src)
    assert info.duration == pytest.approx(2.0, abs=0.1)
    assert "mov" in info.format_names and "mp4" in info.format_names
    assert info.bit_rate is not None and info.bit_rate > 0
    assert info.size == media.src.stat().st_size
    video = info.video
    assert video is not None
    assert (video.codec, video.width, video.height, video.rotation) == ("h264", 160, 120, 0)
    assert (video.display_width, video.display_height) == (160, 120)
    assert video.avg_frame_rate == video.real_frame_rate == 15.0
    assert video.frame_count == 30 and not video.variable_frame_rate
    assert info.audio is not None and info.audio.codec == "aac"
    assert (info.audio.sample_rate, info.audio.channels) == (22050, 1)


def test_probe_reads_the_display_rotation(media: Media) -> None:
    video = ffmpeg.probe(media.rotated).video
    assert video is not None
    assert (video.width, video.height) == (160, 120)
    assert video.rotation == 270  # -display_rotation 90 turns it a quarter anticlockwise
    assert (video.display_width, video.display_height) == (120, 160)


def test_probe_sees_a_variable_frame_rate(media: Media) -> None:
    video = ffmpeg.probe(media.vfr).video
    assert video is not None and video.variable_frame_rate
    assert video.avg_frame_rate is not None and video.avg_frame_rate < 13


def test_probe_without_one_of_the_streams(media: Media) -> None:
    silent = ffmpeg.probe(media.silent)
    assert silent.video is not None and silent.audio is None
    sound = ffmpeg.probe(media.sound)
    assert sound.video is None and sound.audio is not None


def test_broken_files(media: Media, tmp_path: Path) -> None:
    noise = tmp_path / "noise.mp4"
    noise.write_bytes(bytes(range(256)) * 40)
    empty = tmp_path / "empty.mp4"
    empty.touch()
    assert kind_of(lambda: ffmpeg.probe(noise)) == "corrupt"
    assert kind_of(lambda: ffmpeg.probe(media.cut)) == "corrupt"
    assert kind_of(lambda: ffmpeg.probe(empty)) == "empty"
    assert kind_of(lambda: ffmpeg.probe(tmp_path / "gone.mp4")) == "io"
    assert kind_of(lambda: ffmpeg.probe(tmp_path)) == "io"
    assert kind_of(lambda: gray(noise)) == "corrupt"
    assert kind_of(lambda: gray(media.cut)) == "corrupt"


def test_a_time_out_kills_ffprobe(media: Media, processes: list[subprocess.Popen[bytes]]) -> None:
    assert kind_of(lambda: ffmpeg.probe(media.src, timeout=1e-9)) == "timeout"
    assert all_ended(processes)


# --------------------------------------------------------------------------- local files only


NAMES = [
    "-x.mp4",
    "-i.mp4",
    "with spaces .mp4",
    "فيديو العيد.mp4",
    "party 🎉 😀.mp4",
]
if sys.platform != "win32":  # Windows refuses ":" and "|" in names
    NAMES += ["file:.mp4", "concat:a|b.mp4", "http:example.com.mp4", "pipe:0.mp4"]


@pytest.mark.parametrize("name", NAMES)
def test_odd_names_are_only_ever_local_files(media: Media, tmp_path: Path, name: str) -> None:
    odd = tmp_path / name
    shutil.copyfile(media.src, odd)
    assert ffmpeg.probe(odd).duration == pytest.approx(2.0, abs=0.1)
    assert len(gray(odd)) == 10
    assert len(b"".join(ffmpeg.audio(odd, rate=8000))) > 30000


def test_long_paths_and_names_windows_would_trim(media: Media, tmp_path: Path) -> None:
    folder = tmp_path / ("x" * 120) / ("y" * 120)
    Path(fs_path(folder)).mkdir(parents=True)
    for name in ("long.mp4", "trailing dot.mp4.", "trailing space.mp4 "):
        target = folder / name
        shutil.copyfile(media.src, fs_path(target))
        assert len(str(target)) > 260
        assert ffmpeg.probe(target).size == media.src.stat().st_size, name
        assert ffmpeg.frame_rgb(target, 0.0, 16)[:2] == (16, 12), name


def test_a_relative_name_starting_with_a_dash(
    media: Media, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copyfile(media.src, tmp_path / "-y.mp4")
    monkeypatch.chdir(tmp_path)
    assert ffmpeg.probe(Path("-y.mp4")).video is not None


def test_a_playlist_named_like_a_video_is_refused(media: Media, tmp_path: Path) -> None:
    """Playlists make ffmpeg open other files: they are refused, never followed.

    Without the container whitelist ffmpeg follows this ffconcat list and tries to open
    ``part.mp4``. (Recent ffmpeg already ignores HLS lists with another extension.)
    """
    shutil.copyfile(media.src, tmp_path / "part.mp4")
    playlists = {
        "concat.mp4": "ffconcat version 1.0\nfile 'part.mp4'\n",
        "hls.mp4": "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\npart.mp4\n#EXT-X-ENDLIST\n",
    }
    for name, text in playlists.items():
        playlist = tmp_path / name
        playlist.write_text(text, encoding="utf-8")
        assert kind_of(lambda p=playlist: ffmpeg.probe(p)) == "corrupt", name
        assert kind_of(lambda p=playlist: gray(p)) == "corrupt", name


def test_other_containers_open(media: Media, tmp_path: Path) -> None:
    for suffix in (".mkv", ".mov", ".avi"):
        copy = run_ffmpeg(["-i", str(media.src), "-c:v", "copy", "-an"], tmp_path / f"c{suffix}")
        assert ffmpeg.probe(copy).video is not None, suffix
        assert len(gray(copy)) == 10, suffix


# --------------------------------------------------------------------------- frames


def test_frames_are_sampled_by_time(media: Media) -> None:
    found = gray(media.src)
    assert [f.time for f in found] == pytest.approx([n / 5 for n in range(10)])
    assert all(len(f.gray) == W * H for f in found)
    assert len({f.gray for f in found}) == 10  # testsrc2 moves: every sample differs


def test_a_window_of_frames(media: Media) -> None:
    every = list(ffmpeg.frames(media.src, rate=10, width=W, height=H))
    part = list(ffmpeg.frames(media.src, rate=10, width=W, height=H, start=1.0, duration=0.5))
    assert [f.time for f in part] == pytest.approx([1.0, 1.1, 1.2, 1.3, 1.4])
    for frame in part:
        same = every[round(frame.time * 10)]
        assert difference(frame.gray, same.gray) < 2.0


def test_rotated_frames_are_upright(media: Media) -> None:
    shown = list(ffmpeg.frames(media.rotated, rate=5, width=H, height=W))
    turned = list(ffmpeg.frames(media.turned, rate=5, width=H, height=W))
    plain = list(ffmpeg.frames(media.src, rate=5, width=H, height=W))
    assert len(shown) == len(turned) == 10
    for a, b, c in zip(shown, turned, plain, strict=True):
        assert difference(a.gray, b.gray) < 1.0
        assert difference(a.gray, c.gray) > 10.0


def test_a_variable_frame_rate_does_not_shift_the_samples(media: Media) -> None:
    steady = gray(media.src)
    varying = gray(media.vfr)
    assert abs(len(varying) - len(steady)) <= 1
    assert [f.time for f in varying] == pytest.approx([f.time for f in steady][: len(varying)])
    # A dropped frame is replaced by its neighbour, so each sample stays close to the original.
    close = [difference(a.gray, b.gray) for a, b in zip(steady, varying, strict=False)]
    assert sorted(close)[len(close) // 2] < 8.0


def test_frames_of_a_file_without_video(media: Media) -> None:
    with pytest.raises(ReaderError) as caught:
        gray(media.sound)
    assert caught.value.kind == "corrupt" and "no video stream" in str(caught.value)


def test_cancel_while_decoding(media: Media, processes: list[subprocess.Popen[bytes]]) -> None:
    seen = []
    frames = ffmpeg.frames(
        media.src, rate=15, width=W, height=H, timeout=30, cancelled=lambda: bool(seen)
    )
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        for frame in frames:
            seen.append(frame)
    assert len(seen) == 1
    assert time.monotonic() - started < 5
    assert all_ended(processes)


def test_closing_the_frames_early(media: Media, processes: list[subprocess.Popen[bytes]]) -> None:
    frames = ffmpeg.frames(media.src, rate=15, width=W, height=H, timeout=30)
    assert processes == []  # nothing runs before the first frame is asked for
    next(frames)
    frames.close()
    assert all_ended(processes)


def test_the_default_time_out_probes_the_length(
    media: Media, processes: list[subprocess.Popen[bytes]]
) -> None:
    assert len(gray(media.src)) == 10
    assert len(processes) == 2  # ffprobe for the length, then ffmpeg
    assert len(gray(media.src, timeout=30)) == 10
    assert len(processes) == 3


# --------------------------------------------------------------------------- one picture


def test_one_rgb_frame_fits_the_longer_side(media: Media) -> None:
    assert ffmpeg.frame_rgb(media.src, 0.5, 64)[:2] == (64, 48)
    width, height, rgb = ffmpeg.frame_rgb(media.rotated, 0.5, 64)
    assert (width, height, len(rgb)) == (48, 64, 48 * 64 * 3)
    assert ffmpeg.frame_rgb(media.src, 0.5, 1000)[:2] == (160, 120)  # never enlarged


def test_a_frame_past_the_end_falls_back_to_the_first(media: Media) -> None:
    late = ffmpeg.frame_rgb(media.src, 99.0, 32)
    first = ffmpeg.frame_rgb(media.src, 0.0, 32)
    assert late == first


def test_one_frame_of_a_file_without_video(media: Media) -> None:
    assert kind_of(lambda: ffmpeg.frame_rgb(media.sound, 0.0, 32)) == "corrupt"


# --------------------------------------------------------------------------- audio


def test_audio_is_mono_16_bit_pcm_in_blocks(media: Media) -> None:
    blocks = list(ffmpeg.audio(media.src, rate=8000))
    assert all(len(b) == 16000 for b in blocks[:-1])
    total = sum(len(b) for b in blocks)
    assert total % 2 == 0
    assert total == pytest.approx(2 * 8000 * 2.0, rel=0.05)
    samples = memoryview(b"".join(blocks)).cast("h")
    assert max(abs(s) for s in samples) > 1000  # the sine tone is there


def test_a_window_of_audio(media: Media) -> None:
    total = sum(len(b) for b in ffmpeg.audio(media.src, rate=8000, start=0.5, duration=1.0))
    assert total == pytest.approx(2 * 8000 * 1.0, rel=0.05)


def test_audio_of_files_with_and_without_sound(media: Media) -> None:
    assert len(b"".join(ffmpeg.audio(media.sound, rate=8000))) > 30000
    with pytest.raises(ReaderError) as caught:
        list(ffmpeg.audio(media.silent, rate=8000))
    assert caught.value.kind == "corrupt" and "no audio stream" in str(caught.value)
