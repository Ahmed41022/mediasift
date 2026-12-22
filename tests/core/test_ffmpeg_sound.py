"""Decoding sound to be drawn and played: ``peaks`` and ``pcm`` of the ffmpeg wrapper."""

from __future__ import annotations

import random
import struct
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled, ReaderError
from tests.media.audio import encode, tone, write_wav
from tests.media.ffmpeg_util import requires_ffmpeg

pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


@pytest.fixture(scope="module")
def steps(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Four seconds: silence, a quiet tone, a loud tone, silence."""
    sound = tone(440, 4.0)
    second = len(sound) // 4
    for part, level in enumerate((0.0, 0.2, 1.6, 0.0)):
        sound[part * second : (part + 1) * second] *= level
    return write_wav(tmp_path_factory.mktemp("steps") / "steps.wav", sound)


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[bytes]]:
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        started.append(real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", popen)
    return started


# --------------------------------------------------------------------------- the outline, alone


def outline_of(samples: list[int], limit: int, cuts: random.Random) -> ffmpeg._Outline:
    outline, at = ffmpeg._Outline(limit), 0
    while at < len(samples):
        size = cuts.randint(1, 9000)
        outline.add(struct.pack(f"<{len(samples[at : at + size])}h", *samples[at : at + size]))
        at += size
    return outline


@pytest.mark.parametrize("count", [1, 79, 80, 81, 5000, 123_457])
def test_the_outline_is_the_lowest_and_highest_of_each_part(count: int) -> None:
    rng = random.Random(count)
    samples = [rng.randint(-32768, 32767) for _ in range(count)]
    outline = outline_of(samples, 16, rng)
    lows, highs = outline.finish()
    step = outline._step
    parts = [samples[at : at + step] for at in range(0, count, step)]
    # The part being filled when the parts were joined may have been cut short.
    assert outline.samples == count and abs(len(lows) - len(parts)) <= 1
    assert (min(lows), max(highs)) == (min(samples), max(samples))
    assert lows[: len(parts) - 1] == [min(part) for part in parts[:-1]]
    assert highs[: len(parts) - 1] == [max(part) for part in parts[:-1]]


def test_the_outline_of_hours_stays_small() -> None:
    outline = ffmpeg._Outline(100)
    second = bytes(2 * ffmpeg.PEAK_RATE)
    most = 0
    for _ in range(3 * 3600):
        outline.add(second)
        most = max(most, len(outline._lows))
    assert most <= 2 * 100 + 100
    assert outline.samples == 3 * 3600 * ffmpeg.PEAK_RATE


# --------------------------------------------------------------------------- waveforms


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_the_waveform_shows_what_is_loud_and_where(steps: Path) -> None:
    found = ffmpeg.peaks(steps, 8)
    assert found.duration == pytest.approx(4.0, abs=0.02)
    assert len(found.lows) == len(found.highs) == 8
    assert found.highs == pytest.approx([0, 0, 0.1, 0.1, 0.8, 0.8, 0, 0], abs=0.03)
    assert found.lows == pytest.approx([0, 0, -0.1, -0.1, -0.8, -0.8, 0, 0], abs=0.03)
    assert max(ffmpeg.peaks(steps, 1).highs) == pytest.approx(0.8, abs=0.03)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_more_points_than_the_sound_has_parts(tmp_path: Path) -> None:
    short = write_wav(tmp_path / "short.wav", tone(440, 0.1))
    found = ffmpeg.peaks(short, 1000)
    assert len(found.lows) == len(found.highs) == 1000
    assert all(-1 <= low <= high <= 1 for low, high in zip(found.lows, found.highs, strict=True))
    with pytest.raises(ValueError, match="points"):
        ffmpeg.peaks(short, 0)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_waveform_can_be_cancelled_and_leaves_nothing_running(
    steps: Path, processes: list[subprocess.Popen[bytes]]
) -> None:
    calls = iter([False, False])
    with pytest.raises(JobCancelled):
        ffmpeg.peaks(steps, 10, cancelled=lambda: next(calls, True))
    assert all(p.poll() is not None for p in processes)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_what_is_not_sound_is_refused(tmp_path: Path) -> None:
    text = tmp_path / "a.mp3"
    text.write_text("not a song\n" * 100, encoding="utf-8")
    for call in (
        lambda: ffmpeg.peaks(text, 10),
        lambda: list(ffmpeg.pcm(text, rate=44100, channels=2)),
    ):
        with pytest.raises(ReaderError) as caught:
            call()
        assert caught.value.kind == "corrupt"


# --------------------------------------------------------------------------- playing


def samples_of(blocks: list[bytes], channels: int) -> np.ndarray[Any, np.dtype[np.int16]]:
    return np.frombuffer(b"".join(blocks), dtype="<i2").reshape(-1, channels)


@pytest.mark.ffmpeg
@requires_ffmpeg
@pytest.mark.parametrize("suffix", [".wav", ".mp3", ".opus", ".flac"])
def test_playing_from_the_middle(steps: Path, tmp_path: Path, suffix: str) -> None:
    path = steps if suffix == ".wav" else encode(steps, tmp_path / f"a{suffix}")
    blocks = list(ffmpeg.pcm(path, rate=48000, channels=2, start=2.0))
    assert {len(block) for block in blocks[:-1]} == {4800 * 2 * 2}
    sound = samples_of(blocks, 2)
    assert len(sound) / 48000 == pytest.approx(2.0, abs=0.1)
    assert np.array_equal(sound[:, 0], sound[:, 1])
    middle = np.abs(sound[4800:38400].astype(int)).max() / 32768
    end = np.abs(sound[62400:].astype(int)).max() / 32768
    assert middle > 0.5 and end < 0.05  # one channel shared out to two is 3 dB lower


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_playing_from_past_the_end_is_silent_and_not_an_error(steps: Path) -> None:
    assert list(ffmpeg.pcm(steps, rate=44100, channels=1, start=60.0)) == []


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_stopping_ends_the_decoder(
    tmp_path: Path, processes: list[subprocess.Popen[bytes]]
) -> None:
    long = write_wav(tmp_path / "long.wav", np.tile(tone(300, 1.0), 60))
    blocks = ffmpeg.pcm(long, rate=44100, channels=2)
    assert processes == []  # nothing runs before it is asked for
    first = next(blocks)
    assert len(first) == 4410 * 4
    blocks.close()
    assert processes and all(p.poll() is not None for p in processes)


@pytest.mark.parametrize("bad", [{"rate": 0}, {"channels": 0}, {"start": -1.0}])
def test_bad_values(tmp_path: Path, bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ffmpeg.pcm(tmp_path / "a.mp3", **({"rate": 8000, "channels": 1} | bad))


def test_blocks_hold_whole_samples_only() -> None:
    def cut() -> Any:
        yield from (b"12345678", b"123456", b"1")

    assert list(ffmpeg._whole_samples(cut(), 4)) == [b"12345678", b"1234"]
