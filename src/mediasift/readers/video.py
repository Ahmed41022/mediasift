"""Video reader on top of ffprobe and ffmpeg (``core.ffmpeg``), which are separate programs.

Metadata comes from one ffprobe run: the size as shown (after the display rotation), the
length, codec, bit rate, the container's creation time, camera and place, and what later
video features and the keeper rules need (frame rate, whether the rate varies, the audio stream,
the picture's own bit rate, colour depth and HDR, the program that wrote the file, a Live
Photo's pairing key). Pictures are one poster frame, for thumbnails and the compare view.

Without ffmpeg the reader is *unavailable*, never an error: video files are then skipped
with an explanation, as HEIC is without its optional library.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import VIDEO_EXTENSIONS, MediaMetadata

POSTER_FRACTION = 0.1
POSTER_LATEST = 5.0
"""The poster frame is taken at 10% of the length, at most 5 s in.

The first frame is often black or a fade-in; a little way in shows what the video is about.
Not further than 5 s, so a long recording needs little seeking and decoding.
"""


def poster_time(duration: float | None) -> float:
    """Where the poster frame is taken, in seconds (0 when the length is unknown)."""
    if duration is None or duration <= 0:
        return 0.0
    return min(duration * POSTER_FRACTION, POSTER_LATEST)


class VideoReader:
    """Reads every video extension through ffprobe and ffmpeg."""

    name = "video"
    version = 2  # 2: video_bitrate, bit_depth, hdr and encoder in extra
    extensions = VIDEO_EXTENSIONS

    def __init__(
        self,
        probe_timeout: float = ffmpeg.PROBE_TIMEOUT,
        frame_timeout: float = ffmpeg.FRAME_TIMEOUT,
    ) -> None:
        if probe_timeout <= 0 or frame_timeout <= 0:
            raise ValueError("time-outs must be positive")
        self.probe_timeout = probe_timeout
        self.frame_timeout = frame_timeout

    def available(self) -> bool:
        """True when both ffmpeg and ffprobe are found. Never raises."""
        return ffmpeg.available()

    def read_metadata(self, path: Path) -> MediaMetadata:
        """Facts from the container and its first video and audio streams.

        Raises ``ReaderError``: ``corrupt`` also for a file without a video stream (an
        audio file named ``.mp4`` is not a video), and the kinds of :func:`ffmpeg.probe`.
        """
        info = ffmpeg.probe(path, timeout=self.probe_timeout)
        if info.video is None:
            raise ReaderError("the file has no video stream", kind="corrupt")
        return metadata_from_probe(info)

    def load_image(self, path: Path, max_side: int) -> Image.Image:
        """An upright RGB poster frame (:func:`poster_time`), longer side at most ``max_side``."""
        if max_side < 1:
            raise ValueError("max_side must be at least 1")
        info = ffmpeg.probe(path, timeout=self.probe_timeout)
        if info.video is None:
            raise ReaderError("the file has no video stream", kind="corrupt")
        width, height, rgb = ffmpeg.frame_rgb(
            path, poster_time(info.duration), max_side, self.frame_timeout, info=info
        )
        return Image.frombytes("RGB", (width, height), rgb)


def metadata_from_probe(info: ffmpeg.Probe) -> MediaMetadata:
    """:class:`MediaMetadata` of a video. ``orientation`` stays None: that is EXIF's.

    The rotation is in ``extra["rotation"]`` and already applied to width and height. Only
    JSON values go into ``extra``.
    """
    video = info.video
    if video is None:
        raise ReaderError("the file has no video stream", kind="corrupt")
    taken = info.creation_time
    place = info.location
    extra: dict[str, Any] = {
        "rotation": video.rotation,
        "fps": video.avg_frame_rate,
        "vfr": video.variable_frame_rate,
        "has_audio": info.audio is not None,
        "audio_codec": info.audio.codec if info.audio is not None else None,
        "container": info.format_names[0] if info.format_names else None,
        "video_bitrate": video.bit_rate,
        "bit_depth": video.bit_depth,
        "hdr": video.hdr,
        "encoder": info.encoder,
    }
    if info.content_identifier is not None:
        extra["content_identifier"] = info.content_identifier
    return MediaMetadata(
        width=video.display_width,
        height=video.display_height,
        taken_at=taken,
        taken_source="container" if taken is not None else None,
        camera_make=info.make,
        camera_model=info.model,
        gps_lat=place[0] if place else None,
        gps_lon=place[1] if place else None,
        codec=video.codec,
        extra=extra,
        duration_ms=round(info.duration * 1000) if info.duration is not None else None,
        bitrate=info.bit_rate,
    )
