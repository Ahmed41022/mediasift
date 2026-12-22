"""Generated audio: pure NumPy WAV files plus ffmpeg-encoded variants.

``wav``-level functions need no ffmpeg. Encoding to mp3, flac, ogg, m4a and opus, tag
edits and bitrate variants use ffmpeg and should be guarded with :data:`requires_ffmpeg`.
"""

from __future__ import annotations

import base64
import struct
import subprocess
import wave
from functools import cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from tests.media.ffmpeg_util import (
    FFMPEG,
    requires_ffmpeg,
    run_ffmpeg,
    run_ffmpeg_with_tags,
)

__all__ = [
    "RATE",
    "add_silence",
    "encode",
    "encoder_for",
    "encoders",
    "melody",
    "noise",
    "read_wav",
    "requires_ffmpeg",
    "resampled",
    "retag",
    "silence",
    "song",
    "sound_video",
    "strip_tags",
    "tone",
    "trim_samples",
    "with_cover",
    "write_wav",
]

RATE = 22050
Samples = NDArray[np.float32]

# Codec arguments per output suffix.
_CODECS: dict[str, list[str]] = {
    ".mp3": ["-c:a", "libmp3lame"],
    ".flac": ["-c:a", "flac"],
    ".ogg": ["-c:a", "libvorbis"],
    ".m4a": ["-c:a", "aac"],
    ".opus": ["-c:a", "libopus"],
    ".wav": ["-c:a", "pcm_s16le"],
    ".m4b": ["-c:a", "aac"],
    ".aac": ["-c:a", "aac"],
    ".oga": ["-c:a", "flac"],
    ".wma": ["-c:a", "wmav2"],
    ".amr": ["-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1"],
    ".aif": ["-c:a", "pcm_s16be"],
    ".aiff": ["-c:a", "pcm_s16be"],
    ".mka": ["-c:a", "libvorbis"],
    ".wv": ["-c:a", "wavpack"],
}

# These muxers write ID3 tags only when asked.
_TAG_OPTIONS = {suffix: ["-write_id3v2", "1"] for suffix in (".aif", ".aiff", ".aac")}


def tone(freq: float = 440.0, duration: float = 1.5, rate: int = RATE) -> Samples:
    """A sine tone with short fades so it does not click."""
    t = np.arange(int(duration * rate), dtype=np.float64) / rate
    out = 0.5 * np.sin(2 * np.pi * freq * t)
    fade = min(len(t) // 10, int(0.02 * rate))
    if fade:
        ramp = np.linspace(0, 1, fade)
        out[:fade] *= ramp
        out[-fade:] *= ramp[::-1]
    return out.astype(np.float32)


def melody(seed: int, duration: float = 2.5, rate: int = RATE) -> Samples:
    """Notes from a pentatonic scale with harmonics and decay; the tune depends on the seed."""
    rng = np.random.Generator(np.random.PCG64(seed))
    scale = np.array([0, 2, 4, 7, 9]) + int(rng.integers(0, 12))
    out = np.zeros(int(duration * rate), dtype=np.float64)
    pos = 0
    while pos < len(out):
        length = int(rng.choice([0.15, 0.25, 0.4]) * rate)
        note = int(rng.choice(scale)) + 12 * int(rng.integers(0, 2))
        freq = 220.0 * 2 ** (note / 12)
        n = min(length, len(out) - pos)
        t = np.arange(n) / rate
        wave_ = sum(a * np.sin(2 * np.pi * freq * k * t) for k, a in ((1, 1.0), (2, 0.4), (3, 0.2)))
        out[pos : pos + n] += wave_ * np.exp(-4 * t / (length / rate)) * 0.3
        pos += n
    return np.clip(out, -1, 1).astype(np.float32)


def noise(seed: int, duration: float = 1.5, rate: int = RATE) -> Samples:
    """White noise at moderate level."""
    rng = np.random.Generator(np.random.PCG64(seed))
    return (rng.uniform(-0.4, 0.4, int(duration * rate))).astype(np.float32)


def song(seed: int, duration: float = 4.0, rate: int = RATE) -> Samples:
    """A tune over a bass line and drum-like noise hits, all from the seed.

    Richer than :func:`melody` alone, as real music is: the hits spread energy over every
    band at their own moments, and the bass adds harmonics of its own, so the spectrum
    changes in many places at once rather than one note at a time.
    """
    rng = np.random.Generator(np.random.PCG64(seed + 10_000))
    n = int(duration * rate)
    lead = melody(seed + 10_000, duration, rate).astype(np.float64)  # not melody(seed)
    bass = np.zeros(n)
    beat = int(0.5 * rate)
    root = 55.0 * 2 ** (int(rng.integers(0, 12)) / 12)
    for start in range(0, n, beat):
        freq = root * 2 ** (int(rng.choice([0, 3, 5, 7, 10])) / 12)
        t = np.arange(min(beat, n - start)) / rate
        tone = sum(a * np.sin(2 * np.pi * freq * k * t) for k, a in ((1, 1.0), (2, 0.6), (4, 0.4)))
        bass[start : start + t.size] = tone * np.exp(-3 * t)
    hits = np.zeros(n)
    step = int(0.25 * rate)
    length = int(0.08 * rate)
    for start in range(0, n - length, step):
        if rng.random() < 0.6:
            decay = np.exp(-np.arange(length) / (0.015 * rate))
            hits[start : start + length] += rng.uniform(-1, 1, length) * decay
    mix = 0.6 * lead + 0.25 * bass + 0.2 * hits
    return (0.8 * mix / max(1e-9, float(np.abs(mix).max()))).astype(np.float32)


def silence(duration: float = 2.0, rate: int = RATE) -> Samples:
    """Digital silence."""
    return np.zeros(int(duration * rate), np.float32)


def add_silence(
    samples: Samples, lead: float = 0.5, trail: float = 0.5, rate: int = RATE
) -> Samples:
    """Pad with silence in front and behind."""
    return np.concatenate(
        [np.zeros(int(lead * rate), np.float32), samples, np.zeros(int(trail * rate), np.float32)]
    )


def trim_samples(samples: Samples, start: float, duration: float, rate: int = RATE) -> Samples:
    """A slice of the signal."""
    a = int(start * rate)
    return samples[a : a + int(duration * rate)]


def write_wav(path: Path, samples: Samples, rate: int = RATE) -> Path:
    """16-bit mono PCM WAV using only the standard library."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm.tobytes())
    return path


def read_wav(path: Path) -> tuple[Samples, int]:
    """Samples as float32 in -1..1 and the sample rate."""
    with wave.open(str(path), "rb") as f:
        raw = f.readframes(f.getnframes())
        rate = f.getframerate()
    return (np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32767), rate


def encode(src_wav: Path, out: Path, bitrate: str | None = None) -> Path:
    """Encode a WAV to the format implied by ``out``'s suffix (optionally at a given bitrate)."""
    args = ["-i", str(src_wav), *_CODECS[out.suffix.lower()]]
    if bitrate is not None:
        args += ["-b:a", bitrate]
    return run_ffmpeg(args, out)


def resampled(src: Path, out: Path, rate: int) -> Path:
    """The same sound at another sample rate (ffmpeg's resampler), as a 16-bit WAV."""
    return run_ffmpeg(["-i", str(src), "-ar", str(rate), "-c:a", "pcm_s16le"], out)


def retag(src: Path, out: Path, tags: dict[str, str]) -> Path:
    """Copy the audio and write new tags (title, artist, album ...)."""
    options = _TAG_OPTIONS.get(out.suffix.lower(), [])
    return run_ffmpeg_with_tags(["-i", str(src), "-c", "copy", *options], out, tags)


def encoder_for(suffix: str) -> str | None:
    """The ffmpeg encoder :func:`encode` uses for ``suffix``; None when it has none."""
    args = _CODECS.get(suffix)
    return None if args is None else args[1]


@cache
def encoders() -> frozenset[str]:
    """The names of the audio encoders the installed ffmpeg has."""
    assert FFMPEG is not None
    listed = subprocess.run(
        [FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True, check=True
    ).stdout
    return frozenset(parts[1] for parts in map(str.split, listed.splitlines()) if len(parts) > 1)


def with_cover(src: Path, picture: Path, out: Path) -> Path:
    """``src`` with ``picture`` (PNG or JPEG) stored in it as its cover.

    Ogg has no picture streams: its covers are a FLAC picture block in a text tag.
    """
    suffix = out.suffix.lower()
    if suffix in (".ogg", ".oga", ".opus"):
        mime = b"image/png" if picture.suffix.lower() == ".png" else b"image/jpeg"
        data = picture.read_bytes()
        block = struct.pack(">II", 3, len(mime)) + mime
        block += struct.pack(">IIIII", 0, 0, 0, 0, 0) + struct.pack(">I", len(data)) + data
        tag = base64.b64encode(block).decode("ascii")
        return retag(src, out, {"METADATA_BLOCK_PICTURE": tag})
    if suffix == ".mka":
        mime_type = "image/png" if picture.suffix.lower() == ".png" else "image/jpeg"
        args = ["-i", str(src), "-attach", str(picture), "-c", "copy"]
        args += ["-metadata:s:t", f"mimetype={mime_type}", "-metadata:s:t", "filename=cover.png"]
        return run_ffmpeg(args, out)
    args = ["-i", str(src), "-i", str(picture), "-map", "0:a", "-map", "1:v", "-c", "copy"]
    return run_ffmpeg([*args, "-disposition:v", "attached_pic", *_TAG_OPTIONS.get(suffix, [])], out)


def strip_tags(src: Path, out: Path) -> Path:
    """Copy the audio without any tags."""
    return run_ffmpeg(["-i", str(src), "-c", "copy"], out)


# Pictures to put sound under: lavfi sources that look nothing alike.
_PICTURES = {
    "mandelbrot": "mandelbrot=size={w}x{h}:rate={fps}:start_scale=3.0:end_scale=0.05",
    "life": "life=size={w}x{h}:rate={fps}:ratio=0.15:seed=7:mold=10:life_color=#00ff00",
    "testsrc2": "testsrc2=size={w}x{h}:rate={fps}",
}


def sound_video(
    sound: Path,
    out: Path,
    picture: str | Path = "mandelbrot",
    *,
    codec: str = "aac",
    bitrate: str | None = "48k",
    size: tuple[int, int] = (160, 120),
    fps: int = 10,
) -> Path:
    """A video whose sound is ``sound`` (any audio file) and whose picture is ``picture``.

    ``picture`` is a lavfi source name (``mandelbrot``, ``life``, ``testsrc2``) or a video
    file whose picture is kept as it is. The video lasts as long as the sound. ``codec`` is
    an ffmpeg audio encoder (``aac``, ``libopus``, ``libmp3lame``, ``pcm_s16le``); the
    container follows the suffix of ``out``. The same sound under two pictures, or under
    one picture with two codecs, gives the copies whose sound is all they share.
    """
    if isinstance(picture, Path):
        video = ["-i", str(picture)]
        encode_video = ["-c:v", "copy"]
    else:
        w, h = size
        video = ["-f", "lavfi", "-i", _PICTURES[picture].format(w=w, h=h, fps=fps)]
        encode_video = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    audio = ["-c:a", codec] + (["-b:a", bitrate] if bitrate is not None else [])
    args = [*video, "-i", str(sound), "-map", "0:v:0", "-map", "1:a:0", *encode_video, *audio]
    return run_ffmpeg([*args, "-shortest"], out)
