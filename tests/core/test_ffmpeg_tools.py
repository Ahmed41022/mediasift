"""The ffmpeg wrapper without ffmpeg: finding the tools, the runner, reading ffprobe's answer.

The runner is exercised with small Python programs, so time-outs, cancels and early closes
are tested the same way on every computer, and no process may be left running.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled, ReaderError


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[bytes]]:
    """Every process the wrapper starts during the test."""
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        process: subprocess.Popen[bytes] = real(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", popen)
    return started


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def stream(
    cmd: list[str],
    *,
    timeout: float = 30.0,
    cancelled: Callable[[], bool] | None = None,
    chunk_size: int = 4,
) -> Iterator[bytes]:
    def failed(code: int, stderr: str) -> ReaderError:
        return ReaderError(f"{code}|{stderr}", kind="corrupt")

    return ffmpeg._stream(
        cmd,
        chunk_size=chunk_size,
        timeout=timeout,
        cancelled=cancelled,
        what="running the test",
        failed=failed,
    )


def all_ended(processes: list[subprocess.Popen[bytes]]) -> bool:
    return bool(processes) and all(p.poll() is not None for p in processes)


# --------------------------------------------------------------------------- finding the tools


def fake_program(path: Path) -> Path:
    path.write_text("not really a program\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_explicit_paths_are_used(tmp_path: Path) -> None:
    mpeg = fake_program(tmp_path / "my ffmpeg.exe")
    probe = fake_program(tmp_path / "my ffprobe.exe")
    ffmpeg.configure(str(mpeg), str(probe))
    found = ffmpeg.tools()
    assert (found.ffmpeg, found.ffprobe) == (mpeg, probe)
    assert found.available and found.problem is None


def test_an_explicit_path_that_does_not_exist_is_missing_not_path(tmp_path: Path) -> None:
    probe = fake_program(tmp_path / "ffprobe.exe")
    ffmpeg.configure(str(tmp_path / "nowhere" / "ffmpeg.exe"), str(probe))
    found = ffmpeg.tools()
    assert found.ffmpeg is None and found.ffprobe == probe
    assert not found.available and not ffmpeg.available()
    assert found.problem is not None
    assert "nowhere" in found.problem and "[tools] ffmpeg" in found.problem


def test_a_folder_is_not_a_program(tmp_path: Path) -> None:
    ffmpeg.configure(str(tmp_path), str(tmp_path))
    assert ffmpeg.tools().ffmpeg is None and ffmpeg.tools().ffprobe is None


def test_without_settings_the_tools_come_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    mpeg = fake_program(tmp_path / name)
    monkeypatch.setenv("PATH", str(tmp_path))
    ffmpeg.configure("", None)
    found = ffmpeg.tools()
    assert found.ffmpeg is not None and found.ffmpeg.samefile(mpeg)
    assert found.ffprobe is None
    assert found.problem is not None and "ffprobe was not found on PATH" in found.problem


def test_missing_tools_make_every_call_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    ffmpeg.configure()
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0" * 100)
    for call in (
        lambda: ffmpeg.probe(video),
        lambda: ffmpeg.frames(video, rate=1, width=4, height=4, timeout=5),
        lambda: ffmpeg.audio(video, rate=8000, timeout=5),
    ):
        with pytest.raises(ReaderError) as caught:
            call()
        assert caught.value.kind == "unavailable"
        assert "not found on PATH" in str(caught.value)


def test_a_program_that_cannot_start_is_unavailable(tmp_path: Path) -> None:
    broken = fake_program(tmp_path / "ffprobe.exe")
    ffmpeg.configure(str(broken), str(broken))
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0" * 100)
    with pytest.raises(ReaderError) as caught:
        ffmpeg.probe(video)
    assert caught.value.kind == "unavailable"


def test_tools_are_looked_up_once_until_configured_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ffmpeg.shutil, "which", lambda name: calls.append(name))
    ffmpeg.configure()
    seen: list[ffmpeg.Tools] = []
    threads = [threading.Thread(target=lambda: seen.append(ffmpeg.tools())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(seen) == 8 and all(found is seen[0] for found in seen)
    assert calls == ["ffmpeg", "ffprobe"]
    ffmpeg.configure()
    ffmpeg.tools()
    assert len(calls) == 4


# --------------------------------------------------------------------------- the runner


def test_output_comes_in_exact_blocks(processes: list[subprocess.Popen[bytes]]) -> None:
    blocks = list(stream(python("import sys; sys.stdout.buffer.write(b'abcdefghij')")))
    assert blocks == [b"abcd", b"efgh", b"ij"]
    assert all_ended(processes)


def test_a_time_out_kills_the_process(processes: list[subprocess.Popen[bytes]]) -> None:
    started = time.monotonic()
    with pytest.raises(ReaderError) as caught:
        list(stream(python("import time; time.sleep(30)"), timeout=0.3))
    assert caught.value.kind == "timeout"
    assert "longer than 0.3 seconds" in str(caught.value)
    assert time.monotonic() - started < 10
    assert all_ended(processes)


def test_time_spent_by_the_consumer_does_not_count(
    processes: list[subprocess.Popen[bytes]],
) -> None:
    code = "import sys; [sys.stdout.buffer.write(b'abcd') or sys.stdout.flush() for _ in range(3)]"
    received = []
    for block in stream(python(code), timeout=1.0):
        received.append(block)
        time.sleep(0.5)  # a slow consumer: 1.5 s in all, more than the time-out
    assert received == [b"abcd"] * 3
    assert all_ended(processes)


def test_a_cancel_kills_the_process_quickly(processes: list[subprocess.Popen[bytes]]) -> None:
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        list(
            stream(
                python("import time; time.sleep(30)"),
                cancelled=lambda: time.monotonic() - started > 0.2,
            )
        )
    assert time.monotonic() - started < 5
    assert all_ended(processes)


def test_a_launcher_is_killed_with_the_program_it_started() -> None:
    """Package managers put launchers on PATH that run the real ffmpeg as a child.

    The child shares our pipes: if it survived, reading its messages would wait until it
    ended (30 s here), and it would keep running after the cancel.
    """
    child = "import time; time.sleep(30)"
    launcher = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        list(stream(python(launcher), cancelled=lambda: time.monotonic() - started > 1.0))
    assert time.monotonic() - started < 4


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows thing")
def test_no_other_program_is_needed_to_end_a_launcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On a busy computer ``taskkill`` once took longer than its time limit: the child ran on."""

    def no_taskkill(*args: object, **kwargs: object) -> None:
        raise AssertionError("taskkill was used")

    monkeypatch.setattr(ffmpeg.subprocess, "run", no_taskkill)
    note = tmp_path / "alive"
    child = (
        "import pathlib, time\n"
        "for n in range(300):\n"
        f"    pathlib.Path({str(note)!r}).write_text(str(n))\n"
        "    time.sleep(0.05)"
    )
    launcher = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    with pytest.raises(JobCancelled):
        list(stream(python(launcher), cancelled=note.exists))
    time.sleep(0.2)
    before = note.read_text()
    time.sleep(0.5)
    assert note.read_text() == before


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows thing")
def test_without_a_job_object_programs_still_run_and_end(monkeypatch: pytest.MonkeyPatch) -> None:
    class Refused:
        def __init__(self) -> None:
            raise OSError("no job objects here")

    monkeypatch.setattr(ffmpeg, "_JobObject", Refused)
    assert b"".join(stream(python("print('hello')"))).strip() == b"hello"
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        list(
            stream(
                python("import time; time.sleep(30)"),
                cancelled=lambda: time.monotonic() - started > 0.3,
            )
        )
    assert time.monotonic() - started < 20


def test_closing_early_kills_an_endless_producer(
    processes: list[subprocess.Popen[bytes]],
) -> None:
    code = (
        "import itertools, sys; [sys.stdout.buffer.write(b'x' * 65536) for _ in itertools.count()]"
    )
    blocks = stream(python(code), chunk_size=65536)
    assert next(blocks) == b"x" * 65536
    blocks.close()
    assert all_ended(processes)


def test_an_error_in_the_consumer_leaves_nothing_running(
    processes: list[subprocess.Popen[bytes]],
) -> None:
    code = (
        "import itertools, sys; [sys.stdout.buffer.write(b'x' * 1024) for _ in itertools.count()]"
    )
    with pytest.raises(KeyError):
        for _ in stream(python(code), chunk_size=1024):
            raise KeyError("the consumer failed")
    assert all_ended(processes)


def test_a_generator_never_started_starts_nothing(
    processes: list[subprocess.Popen[bytes]],
) -> None:
    blocks = stream(python("import time; time.sleep(30)"))
    blocks.close()
    assert processes == []


def test_a_failure_keeps_only_the_end_of_the_messages(
    processes: list[subprocess.Popen[bytes]],
) -> None:
    code = "import sys; sys.stderr.write('x' * 100000 + 'THE END'); sys.exit(3)"
    with pytest.raises(ReaderError) as caught:
        list(stream(python(code)))
    code_text, _, stderr = str(caught.value).partition("|")
    assert code_text == "3"
    assert stderr.endswith("THE END") and len(stderr) <= ffmpeg.STDERR_LIMIT
    assert all_ended(processes)


def test_decode_time_out_grows_with_the_duration() -> None:
    assert ffmpeg.decode_timeout(None) == ffmpeg.DECODE_TIMEOUT_BASE
    assert ffmpeg.decode_timeout(100.0) == ffmpeg.DECODE_TIMEOUT_BASE + 200.0
    assert ffmpeg.decode_timeout(float("nan")) == ffmpeg.DECODE_TIMEOUT_BASE


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda p: ffmpeg.frames(p, rate=0, width=4, height=4, timeout=1), "rate"),
        (lambda p: ffmpeg.frames(p, rate=1, width=0, height=4, timeout=1), "width"),
        (lambda p: ffmpeg.frames(p, rate=1, width=4, height=4, start=-1, timeout=1), "start"),
        (lambda p: ffmpeg.frames(p, rate=1, width=4, height=4, duration=0, timeout=1), "dur"),
        (lambda p: ffmpeg.audio(p, rate=0, timeout=1), "rate"),
        (lambda p: ffmpeg.frame_rgb(p, 0.0, 0), "max_side"),
    ],
)
def test_bad_arguments_are_refused(
    tmp_path: Path, call: Callable[[Path], object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        call(tmp_path / "a.mp4")


# --------------------------------------------------------------------------- ffprobe's answer


def video_stream(**more: Any) -> dict[str, Any]:
    stream: dict[str, Any] = {
        "index": 0,
        "codec_type": "video",
        "codec_name": "h264",
        "width": 1920,
        "height": 1080,
        "avg_frame_rate": "30000/1001",
        "r_frame_rate": "30000/1001",
        "nb_frames": "300",
        "duration": "10.010000",
        "bit_rate": "8000000",
    }
    stream.update(more)
    return stream


def probe_of(*streams: dict[str, Any], **fmt: Any) -> ffmpeg.Probe:
    return ffmpeg.parse_probe({"streams": list(streams), "format": fmt})


def test_a_plain_answer_is_read() -> None:
    audio = {
        "index": 1,
        "codec_type": "audio",
        "codec_name": "aac",
        "sample_rate": "48000",
        "channels": 2,
        "duration": "10.0",
    }
    info = probe_of(
        video_stream(),
        audio,
        duration="10.010000",
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
        bit_rate="8100000",
        size="10135125",
    )
    assert info.duration == pytest.approx(10.01)
    assert info.format_names == ("mov", "mp4", "m4a", "3gp", "3g2", "mj2")
    assert (info.bit_rate, info.size) == (8100000, 10135125)
    video = info.video
    assert video is not None
    assert (video.codec, video.width, video.height, video.rotation) == ("h264", 1920, 1080, 0)
    assert (video.display_width, video.display_height) == (1920, 1080)
    assert video.avg_frame_rate == pytest.approx(29.97, abs=0.01)
    assert video.frame_count == 300 and not video.variable_frame_rate
    assert info.audio == ffmpeg.AudioStream(1, "aac", 48000, 2, 10.0)


def test_nonsense_values_become_none() -> None:
    info = probe_of(
        video_stream(
            width=0,
            height=-5,
            avg_frame_rate="0/0",
            r_frame_rate="N/A",
            nb_frames="N/A",
            duration="nan",
            bit_rate=True,
        ),
        duration="N/A",
        bit_rate="-1",
        size="",
    )
    video = info.video
    assert video is not None
    assert (video.width, video.height, video.display_width) == (None, None, None)
    assert (video.avg_frame_rate, video.real_frame_rate, video.frame_count) == (None, None, None)
    assert (video.duration, video.bit_rate) == (None, None)
    assert (info.duration, info.bit_rate, info.size) == (None, None, None)


def test_garbage_is_not_trusted() -> None:
    info = ffmpeg.parse_probe({"streams": "nope", "format": {"tags": ["x"], "format_name": 5}})
    assert info.video is None and info.audio is None and info.format_names == ()
    assert dict(info.tags) == {}


def test_the_duration_falls_back_to_the_longest_stream() -> None:
    audio = {"index": 1, "codec_type": "audio", "duration": "12.5"}
    assert probe_of(video_stream(), audio).duration == 12.5


@pytest.mark.parametrize(
    ("more", "rotation"),
    [
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}]}, 90),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 90}]}, 270),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 180}]}, 180),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": -180.0}]}, 180),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 89.6}]}, 270),
        ({"tags": {"rotate": "90"}}, 90),
        ({"tags": {"rotate": "-90"}}, 270),
        ({"tags": {"rotate": "450"}}, 90),
        ({"tags": {"rotate": "sideways"}}, 0),
        ({"side_data_list": [{"side_data_type": "Other", "rotation": 90}]}, 0),
    ],
)
def test_rotation_is_clockwise_and_normalised(more: dict[str, Any], rotation: int) -> None:
    video = probe_of(video_stream(**more)).video
    assert video is not None and video.rotation == rotation
    turned = rotation in (90, 270)
    assert (video.display_width, video.display_height) == ((1080, 1920) if turned else (1920, 1080))


@pytest.mark.parametrize(
    ("more", "depth"),
    [
        ({"pix_fmt": "yuv420p"}, 8),
        ({"pix_fmt": "yuvj422p"}, 8),
        ({"pix_fmt": "nv12"}, 8),
        ({"pix_fmt": "yuv420p10le"}, 10),
        ({"pix_fmt": "yuv422p12be"}, 12),
        ({"pix_fmt": "p010le"}, 10),
        ({"pix_fmt": "yuv420p", "bits_per_raw_sample": "8"}, 8),
        ({"bits_per_raw_sample": "10"}, 10),
        ({"pix_fmt": "yuv420p10le", "bits_per_raw_sample": "N/A"}, 10),
        ({"pix_fmt": "yuv420p10le", "bits_per_raw_sample": "0"}, 10),
        ({"pix_fmt": "bayer_rggb16le"}, None),
        ({"pix_fmt": 5}, None),
        ({}, None),
    ],
)
def test_bit_depth(more: dict[str, Any], depth: int | None) -> None:
    video = probe_of(video_stream(**more)).video
    assert video is not None and video.bit_depth == depth


@pytest.mark.parametrize(
    ("transfer", "hdr"),
    [
        ("smpte2084", True),
        ("arib-std-b67", True),
        ("bt709", False),
        ("unknown", None),
        (None, None),
        (7, None),
    ],
)
def test_hdr_comes_from_the_transfer_curve(transfer: object, hdr: bool | None) -> None:
    video = probe_of(video_stream(color_transfer=transfer)).video
    assert video is not None and video.hdr is hdr


def test_the_program_that_wrote_the_file() -> None:
    assert probe_of(video_stream()).encoder is None
    assert probe_of(video_stream(tags={"encoder": "Lavc61 libx264"})).encoder == "Lavc61 libx264"
    made = probe_of(video_stream(tags={"encoder": "x"}), tags={"ENCODER": "HandBrake 1.7.2"})
    assert made.encoder == "HandBrake 1.7.2"


def test_the_display_matrix_wins_over_the_old_tag() -> None:
    side = [{"side_data_type": "Display Matrix", "rotation": -90}]
    video = probe_of(video_stream(side_data_list=side, tags={"rotate": "180"})).video
    assert video is not None and video.rotation == 90


@pytest.mark.parametrize(
    ("avg", "real", "duration", "variable"),
    [
        ("30/1", "30/1", "10", False),
        ("30000/1001", "30/1", "10", False),  # 0.1%: a rounded constant rate
        ("29/1", "30/1", "0.5", False),  # half a frame over the whole clip
        ("21/2", "15/1", "2", True),  # 40% of the frames dropped
        ("25/1", "30/1", "N/A", True),
    ],
)
def test_variable_frame_rate(avg: str, real: str, duration: str, variable: bool) -> None:
    info = probe_of(video_stream(avg_frame_rate=avg, r_frame_rate=real, duration=duration))
    assert info.video is not None and info.video.variable_frame_rate is variable


def test_cover_pictures_are_not_the_video() -> None:
    cover = video_stream(index=0, codec_name="mjpeg", disposition={"attached_pic": 1})
    real = video_stream(index=1, codec_name="hevc")
    video = probe_of(cover, real).video
    assert video is not None and (video.index, video.codec) == (1, "hevc")
    assert probe_of(cover).video is None


def test_tags_are_lower_case_and_the_container_wins() -> None:
    info = probe_of(
        video_stream(tags={"Creation_Time": "2001-01-01T00:00:00Z", "rotate": "0", "X": "s"}),
        tags={"CREATION_TIME": "2024-06-01T12:34:56.000000Z", "Com.Apple.QuickTime.Make": "Apple"},
    )
    assert info.tags["creation_time"] == "2024-06-01T12:34:56.000000Z"
    assert info.tags["x"] == "s" and info.make == "Apple"
    assert info.creation_time == datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)


def test_camera_and_place_tags() -> None:
    apple = probe_of(
        tags={
            "com.apple.quicktime.make": "Apple",
            "com.apple.quicktime.model": "iPhone 15",
            "com.apple.quicktime.location.ISO6709": "+30.0444+031.2357+020.000/",
            "com.apple.quicktime.content.identifier": "ABCD-1234",
        }
    )
    assert (apple.make, apple.model) == ("Apple", "iPhone 15")
    assert apple.location == (30.0444, 31.2357)
    assert apple.content_identifier == "ABCD-1234"
    android = probe_of(
        tags={
            "com.android.manufacturer": "Google",
            "com.android.model": "Pixel 8",
            "location": "-33.8688+151.2093/",
        }
    )
    assert (android.make, android.model) == ("Google", "Pixel 8")
    assert android.location == (-33.8688, 151.2093)
    none = probe_of(tags={"com.apple.quicktime.make": "  ", "location": "N/A"})
    assert (none.make, none.location, none.content_identifier, none.creation_time) == (
        None,
        None,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2024-06-01T12:34:56.000000Z", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("2024-06-01 12:34:56", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("2024-06-01T15:34:56+03:00", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("2024-06-01T15:34:56+0300", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("2024-06-01T09:34:56-03", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("2024-06-01T12:34:56.123456789Z", datetime(2024, 6, 1, 12, 34, 56, 123456, tzinfo=UTC)),
        ("2024-06-01 12:34:56 UTC", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("2024-13-01T12:34:56Z", None),
        (
            "2024-06-01T12:34:56.000000Z;2024-06-01T12:34:56Z",
            datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC),
        ),
        ("garbage;2024-06-01T12:34:56Z", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("1970-01-01T00:00:00Z;2024-06-01T12:34:56Z", datetime(2024, 6, 1, 12, 34, 56, tzinfo=UTC)),
        ("1970-01-01T00:00:00.000000Z", None),
        ("1904-01-01T00:00:00.000000Z", None),
        ("1970-01-01T00:00:05Z", None),
        ("0000-00-00T00:00:00Z", None),
        ("yesterday", None),
        ("", None),
        (None, None),
    ],
)
def test_creation_time(text: str | None, expected: datetime | None) -> None:
    parsed = ffmpeg.parse_creation_time(text)
    assert parsed == expected
    assert parsed is None or parsed.tzinfo is UTC


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+30.0444+031.2357/", (30.0444, 31.2357)),
        ("+30.0444+031.2357+020.000/", (30.0444, 31.2357)),
        ("-33.8688+151.2093/", (-33.8688, 151.2093)),
        ("+40-075/", (40.0, -75.0)),
        ("+4030.5-07530.0/", (40.508333, -75.5)),
        ("+403000-0753000/", (40.5, -75.5)),
        ("+403000.5-0753000/", (40.500139, -75.5)),
        ("+00.0000+000.0000/", None),
        ("+91.0+000.5/", None),
        ("+45.0+181.0/", None),
        ("+4.5+1.0/", None),
        ("30.0444,31.2357", None),
        ("", None),
    ],
)
def test_iso6709(text: str, expected: tuple[float, float] | None) -> None:
    found = ffmpeg.parse_iso6709(text)
    if expected is None:
        assert found is None
    else:
        assert found == pytest.approx(expected, abs=1e-5)
