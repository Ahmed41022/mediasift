"""Generated copies of one video for the whole-video matcher's tests and quality floors.

Every copy is made from an original :func:`tests.media.video.scene_video` with sound; ffmpeg
runs in threads, as each run is mostly waiting for its own process.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path

from tests.media.audio import song, sound_video, write_wav
from tests.media.ffmpeg_util import run_ffmpeg
from tests.media.video import (
    irregular_frame_rate,
    no_audio,
    reencode,
    rotated,
    scaled,
    scene_video,
    to_container,
    transposed,
    trim,
)

DURATION = 4.0
"""Seconds of every generated video: eight samples, and enough sound to compare (2 s)."""

PICTURE_COPIES = (
    "reencoded",
    "half_size",
    "mkv",
    "mov",
    "30fps",
    "irregular_rate",
    "silent",
)
"""Copies the picture must confirm; ``silent`` and ``irregular_rate`` have no sound."""


def mirrored(src: Path, out: Path) -> Path:
    """The picture flipped left to right, the sound kept as it is: only the sound is shared."""
    args = ["-i", str(src), "-vf", "hflip", "-c:v", "libx264", "-preset", "ultrafast"]
    return run_ffmpeg([*args, "-pix_fmt", "yuv420p", "-c:a", "copy"], out)


def original(folder: Path, seed: int, *, fps: int = 15) -> Path:
    """A scene video of ``seed`` with its melody, ``DURATION`` long: ``s<seed>/original.mp4``
    at 15 frames a second, ``original30.mp4`` at 30 (the same moments, the same sound)."""
    name = "original.mp4" if fps == 15 else f"original{fps}.mp4"
    return scene_video(folder / f"s{seed}" / name, seed, duration=DURATION, fps=fps, audio=True)


def copies(pool: Executor, folder: Path, seed: int, src: Path) -> dict[str, Future[Path]]:
    """Every copy of ``src`` (the original of ``seed``), by variant name, made by ``pool``.

    ``rotated`` (turned by metadata, with the sound) and ``turned`` (the pixels turned, silent)
    show the same upright picture as each other, not as the original.
    """
    where = folder / f"s{seed}"
    make: Mapping[str, Callable[[], Path]] = {
        "reencoded": partial(reencode, src, where / "reencoded.mp4", crf=32),
        "half_size": partial(scaled, src, where / "half.mp4", 80),
        "mkv": partial(to_container, src, where / "remuxed.mkv"),
        "mov": partial(to_container, src, where / "remuxed.mov"),
        "30fps": partial(original, folder, seed, fps=30),
        "irregular_rate": partial(irregular_frame_rate, src, where / "irregular.mp4"),
        "silent": partial(no_audio, src, where / "silent.mp4"),
        "rotated": partial(rotated, src, where / "rotated.mp4", 90),
        "turned": partial(transposed, src, where / "turned.mp4", "cclock"),
        "mirrored": partial(mirrored, src, where / "mirrored.mp4"),
    }
    return {name: pool.submit(job) for name, job in make.items()}


def same_song(work: Path, out: Path, seeds: tuple[int, int]) -> tuple[Path, Path]:
    """One song under two unrelated scenes of the same length, in ``out``: different videos.

    The silent scenes and the song are made in ``work``, outside the library.
    """
    sound = write_wav(work / f"song{seeds[0]}.wav", song(seeds[0], DURATION))
    made = []
    for seed in seeds:
        picture = scene_video(work / f"scene{seed}.mp4", seed, duration=DURATION)
        made.append(sound_video(sound, out / f"song under {seed}.mp4", picture))
    return made[0], made[1]


# --------------------------------------------------------------------------- a small library

LIBRARY_COPIES = {
    "original": "copies/original.mp4",
    "half_size": "copies/half.mp4",
    "reencoded": "copies/reencoded.mp4",
    "mirrored": "copies/mirrored.mp4",
}
"""A whole-video group: the original keeps (largest, highest bit rate), the half-size and
re-encoded copies go, and the mirrored copy shares only the sound."""
LONG, CLIP = "clips/long.mp4", "clips/clip.mp4"
LONG_SECONDS = 10.0
CLIP_START = 3.0
"""A clip group: ``clip.mp4`` is ``long.mp4`` from 3 s to 7 s."""


def small_library(folder: Path) -> dict[str, Path]:
    """The videos of :data:`LIBRARY_COPIES`, :data:`LONG` and :data:`CLIP` in ``folder``."""
    with ThreadPoolExecutor(6) as pool:
        long = pool.submit(scene_video, folder / LONG, 8, duration=LONG_SECONDS, audio=True)
        src = scene_video(folder / LIBRARY_COPIES["original"], 1, duration=DURATION, audio=True)
        made = {
            "half_size": pool.submit(scaled, src, folder / LIBRARY_COPIES["half_size"], 80),
            "reencoded": pool.submit(
                partial(reencode, crf=32), src, folder / LIBRARY_COPIES["reencoded"]
            ),
            "mirrored": pool.submit(mirrored, src, folder / LIBRARY_COPIES["mirrored"]),
            "clip": pool.submit(trim, long.result(), folder / CLIP, CLIP_START, DURATION),
        }
        found = {name: future.result() for name, future in made.items()}
    return {"original": src, "long": long.result(), **found}
