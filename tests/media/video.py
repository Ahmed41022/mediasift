"""Short generated videos and the variants named in the test plan.

The lavfi sources (``testsrc2``, ``mandelbrot``, ``life``) are cheap but look almost the
same from one moment to the next; :func:`scene_video` makes videos whose content changes
over time, for anything that has to tell moments apart.

Each function takes an output path (and a source path for variants) and returns the
output path. Mark tests with :data:`requires_ffmpeg` so they skip cleanly without it.
"""

from __future__ import annotations

import math
import subprocess
from contextlib import suppress
from pathlib import Path

import numpy as np
from PIL import Image

from tests.media.audio import melody, write_wav
from tests.media.corrupt import truncated
from tests.media.ffmpeg_util import FFMPEG, requires_ffmpeg, run_ffmpeg, run_ffmpeg_with_tags
from tests.media.images import scene

__all__ = [
    "CUT_OFFSET",
    "SOURCES",
    "audio_only",
    "camera_video",
    "clip_of_longer",
    "converted",
    "cut_at_keyframe",
    "encoder_problem",
    "frame_rate",
    "irregular_frame_rate",
    "make_video",
    "no_audio",
    "reencode",
    "requires_ffmpeg",
    "rotated",
    "scaled",
    "scene_frames",
    "scene_video",
    "tagged",
    "to_container",
    "transposed",
    "trim",
    "truncated_video",
    "variable_frame_rate",
]

SOURCES = ("testsrc2", "mandelbrot", "life")
_TONES = {"testsrc2": 440, "mandelbrot": 330, "life": 550}

CUT_OFFSET = 0.0
"""Seconds after each whole ``scene_seconds`` step at which :func:`scene_video` cuts.

Video signatures sample every half second, and ffmpeg's ``fps`` filter (rounding to the
nearest output time) shows for the sample at ``t`` the last frame before ``t + 0.25``. Cuts
on whole seconds are then a quarter second away from every picture a sample shows, so a
copy whose frames come a little earlier or later (another frame rate, dropped frames) still
shows the same scene at every sample. Sampling that rounds the other way would need 0.25.
"""

_SCENE_MARGIN = 1.5
"""Scenes are rendered this much larger than the video, so the view can pan and zoom."""


def make_video(
    out: Path,
    source: str = "testsrc2",
    *,
    duration: float = 2.0,
    size: tuple[int, int] = (160, 120),
    fps: int = 15,
    audio: bool = True,
    seed: int = 1,
) -> Path:
    """H.264 (+ AAC sine) clip from a lavfi source; ``seed`` picks the life / mandelbrot variant."""
    w, h = size
    if source == "testsrc2":
        video = f"testsrc2=size={w}x{h}:rate={fps}:duration={duration}"
    elif source == "mandelbrot":
        video = f"mandelbrot=size={w}x{h}:rate={fps}:start_scale=3.0:end_scale=0.05"
    elif source == "life":
        video = f"life=size={w}x{h}:rate={fps}:ratio=0.15:seed={seed}:mold=10:life_color=#00ff00"
    else:
        raise ValueError(f"unknown source {source!r}")
    args = ["-f", "lavfi", "-i", video]
    if audio:
        tone = _TONES[source] + 20 * (seed % 5)
        args += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={tone}:sample_rate=22050:duration={duration}",
        ]
    args += [
        "-t",
        str(duration),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-g",
        str(fps),
    ]
    args += ["-c:a", "aac", "-b:a", "48k"] if audio else ["-an"]
    return run_ffmpeg(args, out)


def _scene_cut(t: float, scene_seconds: float) -> tuple[int, float]:
    """Which scene shows at ``t`` seconds and how far through it (0..1) the view has moved.

    Cuts are at ``CUT_OFFSET + k * scene_seconds`` for k = 1, 2...
    """
    number = max(0, math.floor((t - CUT_OFFSET) / scene_seconds))
    start = number * scene_seconds + CUT_OFFSET if number else 0.0
    length = scene_seconds if number else scene_seconds + CUT_OFFSET
    return number, (t - start) / length


def _view(seed: int, number: int, size: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """Start and end windows (left, top, width) of scene ``number``'s pan and zoom.

    The view moves slowly (a few percent of the picture over a scene): what changes the
    picture from one sample to the next is mostly the cuts, as in ordinary footage.
    """
    w, h = size
    big_w, big_h = w * _SCENE_MARGIN, h * _SCENE_MARGIN
    rng = np.random.Generator(np.random.PCG64([seed, number, 5]))
    width = float(rng.uniform(0.7, 0.8)) * big_w
    left = float(rng.uniform(0.05, 0.95) * (big_w - width))
    top = float(rng.uniform(0.05, 0.95) * (big_h - width * h / w))
    start = np.array([left, top, width])
    move = rng.uniform(-0.05, 0.05, size=3) * np.array([w, h, w])
    end = start + move
    end[2] = min(end[2], big_w * 0.85)
    end[0] = float(np.clip(end[0], 0, big_w - end[2]))
    end[1] = float(np.clip(end[1], 0, big_h - end[2] * h / w))
    return start, end


def scene_frames(
    seed: int,
    *,
    duration: float,
    size: tuple[int, int] = (160, 120),
    fps: int = 15,
    scene_seconds: float = 1.0,
    black_intro: float = 0.0,
    fade: float = 0.0,
) -> list[np.ndarray]:
    """The RGB frames of :func:`scene_video`, (height, width, 3) uint8 each.

    Scene ``k`` is ``images.scene`` of a seed derived from ``seed`` and ``k``, slowly panned
    and zoomed; a new scene starts every ``scene_seconds`` (see :data:`CUT_OFFSET`). Frames
    before ``black_intro`` are black, and the picture then fades in over ``fade`` seconds.
    The content at a moment depends only on the time, not on ``fps``.
    """
    w, h = size
    big = (round(w * _SCENE_MARGIN), round(h * _SCENE_MARGIN))
    pictures: dict[int, Image.Image] = {}
    frames = []
    for index in range(max(1, round(duration * fps))):
        t = index / fps
        number, progress = _scene_cut(t, scene_seconds)
        if number not in pictures:
            pictures[number] = scene(seed * 1000 + number, big)
        start, end = _view(seed, number, size)
        left, top, width = (float(v) for v in start + (end - start) * progress)
        box = (left, top, left + width, top + width * h / w)
        frame = np.asarray(
            pictures[number].resize(size, Image.Resampling.BILINEAR, box=box), dtype=np.float64
        )
        if t < black_intro:
            frame = frame * 0.0
        elif fade > 0 and t < black_intro + fade:
            frame = frame * ((t - black_intro) / fade)
        frames.append(np.clip(np.rint(frame), 0, 255).astype(np.uint8))
    return frames


def scene_video(
    out: Path,
    seed: int = 1,
    *,
    duration: float = 6.0,
    size: tuple[int, int] = (160, 120),
    fps: int = 15,
    scene_seconds: float = 1.0,
    black_intro: float = 0.0,
    fade: float = 0.0,
    audio: bool = False,
) -> Path:
    """H.264 video of :func:`scene_frames`; with ``audio``, an AAC melody of ``seed`` too.

    Unrelated seeds give unrelated videos; the same seed at another ``fps`` gives the same
    content sampled at other moments.
    """
    w, h = size
    frames = scene_frames(
        seed,
        duration=duration,
        size=size,
        fps=fps,
        scene_seconds=scene_seconds,
        black_intro=black_intro,
        fade=fade,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = out.with_name(out.name + ".frames.rgb")
    sound = out.with_name(out.name + ".audio.wav")
    try:
        raw.write_bytes(b"".join(frame.tobytes() for frame in frames))
        args = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps)]
        args += ["-i", str(raw)]
        if audio:
            write_wav(sound, melody(seed, duration=math.ceil(duration)))
            args += ["-i", str(sound), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "48k"]
        else:
            args += ["-an"]
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        args += ["-g", str(fps), "-t", f"{len(frames) / fps:.6f}"]
        return run_ffmpeg(args, out)
    finally:
        for temporary in (raw, sound):
            with suppress(FileNotFoundError):
                temporary.unlink()


def frame_rate(src: Path, out: Path, fps: int = 15) -> Path:
    """A copy at another constant frame rate (frames dropped or repeated by time)."""
    return run_ffmpeg(
        [
            "-i",
            str(src),
            "-vf",
            f"fps={fps}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
        ],
        out,
    )


def reencode(src: Path, out: Path, *, crf: int = 32, codec: str = "libx264") -> Path:
    """Same picture, different bitrate (and codec when given)."""
    return run_ffmpeg(
        [
            "-i",
            str(src),
            "-c:v",
            codec,
            "-crf",
            str(crf),
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-b:a",
            "32k",
        ],
        out,
    )


def scaled(src: Path, out: Path, width: int = 80) -> Path:
    """Downscale keeping the aspect ratio (height rounded to even)."""
    return run_ffmpeg(
        [
            "-i",
            str(src),
            "-vf",
            f"scale={width}:-2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "copy",
        ],
        out,
    )


def to_container(src: Path, out: Path) -> Path:
    """Re-mux without re-encoding; the container follows the suffix of ``out`` (mkv, mov...)."""
    return run_ffmpeg(["-i", str(src), "-c", "copy"], out)


def trim(src: Path, out: Path, start: float = 0.5, duration: float = 1.0) -> Path:
    """A re-encoded part of ``src`` (frame accurate)."""
    return run_ffmpeg(
        [
            "-ss",
            str(start),
            "-i",
            str(src),
            "-t",
            str(duration),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
        ],
        out,
    )


def clip_of_longer(
    out: Path,
    source: str = "testsrc2",
    *,
    long_duration: float = 4.0,
    start: float = 1.0,
    duration: float = 1.5,
) -> tuple[Path, Path]:
    """Build a longer file and a clip cut from it; returns ``(long_file, clip)``."""
    long_file = make_video(
        out.with_name(out.stem + "_long" + out.suffix), source, duration=long_duration
    )
    return long_file, trim(long_file, out, start, duration)


def no_audio(src: Path, out: Path) -> Path:
    """Drop the audio stream, keep the video untouched."""
    return run_ffmpeg(["-i", str(src), "-an", "-c:v", "copy"], out)


def rotated(src: Path, out: Path, degrees: int = 90) -> Path:
    """Same pixels with a display-rotation side data entry (a phone video held sideways)."""
    return run_ffmpeg(["-display_rotation", str(degrees), "-i", str(src), "-c", "copy"], out)


def variable_frame_rate(src: Path, out: Path) -> Path:
    """Randomly drop about 40% of the frames so timestamps are irregular."""
    return run_ffmpeg(
        [
            "-i",
            str(src),
            "-vf",
            "select='lt(random(7),0.6)',setpts=N/FRAME_RATE/TB*1.0",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-an",
        ],
        out,
    )


def truncated_video(src: Path, out: Path, fraction: float = 0.6) -> Path:
    """The first part of the bytes of ``src``: a recording cut short."""
    out.write_bytes(truncated(src.read_bytes(), fraction))
    return out


def irregular_frame_rate(src: Path, out: Path, kept: float = 0.6) -> Path:
    """Randomly drop frames but keep every kept frame's time: a true variable frame rate.

    Unlike :func:`variable_frame_rate`, which renumbers the frames (a shorter, faster video),
    the duration stays and the gaps between frames vary, as in a phone recording.
    """
    return run_ffmpeg(
        [
            "-i",
            str(src),
            "-vf",
            f"select='lt(random(7),{kept})'",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-an",
        ],
        out,
    )


def transposed(src: Path, out: Path, direction: str = "cclock") -> Path:
    """The pixels themselves turned a quarter (``clock`` or ``cclock``), losslessly.

    ``rotated(src, out, 90)`` shows like ``transposed(src, out, "cclock")``.
    """
    return run_ffmpeg(
        [
            "-i",
            str(src),
            "-vf",
            f"transpose={direction}",
            "-c:v",
            "libx264",
            "-qp",
            "0",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-an",
        ],
        out,
    )


def audio_only(src: Path, out: Path) -> Path:
    """Only the audio stream of ``src``, in the container ``out`` names (an ``.mp4`` too)."""
    return run_ffmpeg(["-i", str(src), "-vn", "-c:a", "copy"], out)


def tagged(src: Path, out: Path, tags: dict[str, str]) -> Path:
    """Re-mux with container tags, such as ``creation_time`` or Apple's QuickTime keys.

    For ``.mov`` and ``.mp4`` outputs: ``use_metadata_tags`` makes the mov muxer write any
    key (a Live Photo's ``com.apple.quicktime.content.identifier``). Written without the
    bit-exact flags of :func:`run_ffmpeg`: ffmpeg 9 then leaves ``creation_time`` out.
    """
    return run_ffmpeg_with_tags(
        ["-i", str(src), "-c", "copy", "-movflags", "use_metadata_tags"], out, tags
    )


# --------------------------------------------------------------------------- one source, many files


def encoder_problem(encoder: str, pixel_format: str = "yuv420p") -> str | None:
    """Why this ffmpeg cannot write such a video, for a skip reason; None when it can."""
    if FFMPEG is None:
        return "ffmpeg is not installed"
    command = [FFMPEG, "-hide_banner", "-h", f"encoder={encoder}"]
    text = subprocess.run(command, capture_output=True, text=True, check=False).stdout
    if "Encoder " not in text:
        return f"this ffmpeg has no {encoder}"
    return None if pixel_format in text.split() else f"{encoder} here cannot write {pixel_format}"


def camera_video(
    out: Path,
    source: str,
    *,
    size: tuple[int, int] = (480, 270),
    fps: int = 30,
    duration: float = 2.0,
    grain: int = 8,
) -> Path:
    """A nearly lossless master of a lavfi ``source`` with a tone, to make files from.

    ``grain`` adds the noise of a camera's sensor, which is what makes real footage need bits;
    0 gives a clean picture, like a recorded screen.
    """
    video = f"{source}{':' if '=' in source else '='}size={size[0]}x{size[1]}:rate={fps}"
    args = ["-f", "lavfi", "-i", video, "-f", "lavfi", "-i", "sine=frequency=440"]
    args += ["-t", str(duration)]
    if grain:
        args += ["-vf", f"noise=alls={grain}:allf=t:all_seed=7"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-qp", "8", "-pix_fmt", "yuv420p"]
    return run_ffmpeg([*args, "-c:a", "pcm_s16le"], out)


def converted(
    src: Path,
    out: Path,
    *,
    rate: int | None = None,
    encoder: str = "libx264",
    size: tuple[int, int] | None = None,
    bars: tuple[int, int] | None = None,
    fps: int | None = None,
    pixel_format: str = "yuv420p",
    hdr: bool = False,
    sound: str | None = "aac",
) -> Path:
    """``src`` encoded again without its tags, at ``rate`` bits a second (else good quality).

    ``size`` scales the picture, ``bars`` puts it in the middle of a black frame of that size,
    ``hdr`` marks the colours as HLG, and ``sound`` None leaves the sound out. There is a keyframe
    every second.
    """
    filters = [f"scale={size[0]}:{size[1]}:flags=bicubic"] if size else []
    filters += [f"fps={fps}"] if fps else []
    filters += [f"pad={bars[0]}:{bars[1]}:-1:-1:black"] if bars else []
    if hdr:
        filters += ["setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc"]
    args = ["-i", str(src), *(["-vf", ",".join(filters)] if filters else [])]
    args += ["-c:v", encoder, "-pix_fmt", pixel_format, "-force_key_frames", "expr:gte(t,n_forced)"]
    if encoder == "libx264":
        args += ["-preset", "veryfast"]
    if encoder == "libx265":
        # Its thread pool can take many seconds to start on a busy computer; one thread is quick.
        args += ["-preset", "ultrafast", "-tag:v", "hvc1", "-x265-params"]
        args += ["log-level=error:pools=none:frame-threads=1:wpp=0"]
    if encoder == "libvpx-vp9":
        args += ["-deadline", "realtime", "-cpu-used", "8"]
    args += ["-b:v", str(rate)] if rate else ["-q:v", "3"] if "x26" not in encoder else []
    args += ["-c:a", sound] if sound else ["-an"]
    return run_ffmpeg(args, out)


def cut_at_keyframe(src: Path, out: Path, start: float = 1.0) -> Path:
    """The rest of ``src`` from the keyframe at ``start``, without encoding again."""
    return run_ffmpeg(["-ss", str(start), "-i", str(src), "-c", "copy"], out)
