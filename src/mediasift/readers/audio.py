"""Sound reader on top of ffprobe and ffmpeg (``core.ffmpeg``), which are separate programs.

One ffprobe run gives the length, codec, bit rate and tags. Each format names its tags its
own way (and Ogg keeps them on the stream, not the container), so one table brings them to
MediaSift's names. Text stays exactly as written apart from control characters: tags in a
wrong character set are only *pointed out* (:func:`suggest_tag_text`), never changed here.

The only picture of a sound file is the cover stored in it.
"""

from __future__ import annotations

import io
import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import AUDIO_EXTENSIONS, MediaMetadata
from mediasift.readers.image import (
    DECODE_ERRORS,
    DEFAULT_MAX_PIXELS,
    check_pixels,
    finish_image,
    orientation_to_apply,
    parse_exif,
    pillow_exif,
    request_draft,
    translate_decode_error,
)

NO_PICTURE = "no_picture"
"""Error kind of a sound file with nothing to show. The file itself is fine."""

TAG_KEYS: Mapping[str, tuple[str, ...]] = {
    "artist": ("artist", "author"),
    "album": ("album", "wm/albumtitle"),
    "title": ("title",),
    # Not "wm/track": that old Windows Media tag counts from 0.
    "track": ("track", "tracknumber", "wm/tracknumber"),
    "album_artist": ("album_artist", "albumartist", "album artist", "wm/albumartist"),
    "disc": ("disc", "discnumber", "wm/partofset", "tpos"),
    "genre": ("genre", "wm/genre"),
    "date": ("date", "year", "wm/year", "tdrc", "tyer"),
    "composer": ("composer", "wm/composer"),
    "compilation": ("compilation", "itunescompilation", "wm/iscompilation"),
}
"""MediaSift's tag name and the names formats use for it (lower case), the preferred first."""

_EXTRA_TAGS = ("album_artist", "disc", "genre", "date", "composer")
_FLAGS = {"1": True, "true": True, "yes": True, "0": False, "false": False, "no": False}

_LOSSLESS = frozenset({"flac", "alac", "wavpack", "ape", "tta", "mlp", "truehd", "wmalossless"})
_COMPANDED = frozenset({"pcm_alaw", "pcm_mulaw"})  # telephone "PCM" that throws detail away

# Codecs of single pictures. A sound file may carry such a stream; any other is a film.
_STILL_CODECS = frozenset({"mjpeg", "png", "bmp", "gif", "tiff", "webp"})

# Only these containers hold the time a recording was made; elsewhere it is the encoder's.
_RECORDERS = frozenset({"mov", "wav"})

_COVER_FORMATS = ("JPEG", "PNG", "GIF", "BMP", "WEBP", "TIFF", "MPO")
"""What a cover may be. Anything else Pillow can open (EPS starts a program) is refused."""


class AudioReader:
    """Reads every sound extension through ffprobe and ffmpeg."""

    name = "audio"
    version = 1
    extensions = AUDIO_EXTENSIONS

    def __init__(
        self,
        probe_timeout: float = ffmpeg.PROBE_TIMEOUT,
        picture_timeout: float = ffmpeg.FRAME_TIMEOUT,
        max_pixels: int = DEFAULT_MAX_PIXELS,
    ) -> None:
        if probe_timeout <= 0 or picture_timeout <= 0 or max_pixels < 1:
            raise ValueError("time-outs and max_pixels must be positive")
        self.probe_timeout = probe_timeout
        self.picture_timeout = picture_timeout
        self.max_pixels = max_pixels

    def available(self) -> bool:
        """True when both ffmpeg and ffprobe are found. Never raises."""
        return ffmpeg.available()

    def read_metadata(self, path: Path) -> MediaMetadata:
        """Length, codec, bit rate and tags, from one ffprobe run.

        Raises ``ReaderError``: ``corrupt`` for a file without an audio stream,
        ``unsupported`` for a video under a sound file's name, and the kinds of
        :func:`ffmpeg.probe`.
        """
        return metadata_from_probe(ffmpeg.probe(path, timeout=self.probe_timeout))

    def load_image(self, path: Path, max_side: int) -> Image.Image:
        """The embedded cover, upright RGB, longer side at most ``max_side``.

        Raises ``ReaderError(no_picture)`` when there is no cover or it cannot be shown,
        ``too_large`` for one over the pixel limit, and the kinds of :func:`ffmpeg.probe`.
        """
        if max_side < 1:
            raise ValueError("max_side must be at least 1")
        info = ffmpeg.probe(path, timeout=self.probe_timeout)
        if info.cover is None:
            raise ReaderError("the file has no cover picture", kind=NO_PICTURE)
        try:
            data = ffmpeg.attached_picture(path, info.cover, self.picture_timeout)
            return _decode_cover(data, max_side, self.max_pixels)
        except ReaderError as exc:
            if exc.kind not in ("corrupt", "unsupported", "truncated"):
                raise
            raise ReaderError(f"the cover picture cannot be shown: {exc}", kind=NO_PICTURE) from exc


def _decode_cover(data: bytes, max_side: int, max_pixels: int) -> Image.Image:
    """The cover bytes as a picture, under the picture reader's limits."""
    try:
        with Image.open(io.BytesIO(data), formats=_COVER_FORMATS) as im:
            check_pixels(im.size, max_pixels)
            orientation = orientation_to_apply(im, parse_exif(pillow_exif(im)).orientation)
            request_draft(im, max_side)
            im.load()
            return finish_image(im, max_side, orientation)
    except ReaderError:
        raise
    except DECODE_ERRORS as exc:
        raise translate_decode_error(exc) from exc


# --------------------------------------------------------------------------- metadata


def metadata_from_probe(info: ffmpeg.Probe) -> MediaMetadata:
    """:class:`MediaMetadata` of a sound file. Only JSON values go into ``extra``."""
    audio = info.audio
    if audio is None:
        raise ReaderError("the file has no audio stream", kind="corrupt")
    if info.video is not None and info.video.codec not in _STILL_CODECS:
        # Comparing only its sound would let a film be taken for a copy of a song.
        raise ReaderError("the file is a video, not a sound file", kind="unsupported")
    tags = read_tags(info)
    container = info.format_names[0] if info.format_names else None
    taken = _recorded_at(info, container, tags)
    return MediaMetadata(
        taken_at=taken,
        taken_source="container" if taken is not None else None,
        codec=audio.codec,
        extra=_extra(info, audio, container, tags),
        duration_ms=round(info.duration * 1000) if info.duration is not None else None,
        bitrate=audio.bit_rate or info.bit_rate,
        artist=tags.get("artist"),
        album=tags.get("album"),
        title=tags.get("title"),
        track=tags.get("track"),
    )


def read_tags(info: ffmpeg.Probe) -> dict[str, str]:
    """The file's tags under MediaSift's names (:data:`TAG_KEYS`), empty ones left out."""
    stream = info.audio.tags if info.audio is not None else {}
    written: dict[str, str] = {}
    for holder in (info.container_tags, stream):
        for key, value in holder.items():
            text = _clean(value)
            if text is not None:
                written.setdefault(key, text)
    found = {}
    for name, keys in TAG_KEYS.items():
        for key in keys:
            if key in written:
                found[name] = written[key]
                break
    return found


def _clean(text: str) -> str | None:
    """A tag without control characters and outer blanks; None when nothing is left.

    Line breaks and tabs become spaces so words do not run together. Lone surrogates go
    too: the database cannot store them.
    """
    spaced = re.sub(r"[\t\r\n]+", " ", text)
    kept = "".join(c for c in spaced if unicodedata.category(c) not in ("Cc", "Cs"))
    return kept.strip() or None


def _recorded_at(
    info: ffmpeg.Probe, container: str | None, tags: Mapping[str, str]
) -> datetime | None:
    """When a recording (a voice memo) was made, from the container's creation time.

    A file with an artist, album or track number is a published piece: its creation time is
    when that copy was encoded, and its ``date`` is the release. Neither is when it was taken.
    """
    if container not in _RECORDERS or any(key in tags for key in ("artist", "album", "track")):
        return None
    return info.creation_time


def _extra(
    info: ffmpeg.Probe,
    audio: ffmpeg.AudioStream,
    container: str | None,
    tags: Mapping[str, str],
) -> dict[str, Any]:
    codec = audio.codec or ""
    pcm = codec.startswith("pcm_") and codec not in _COMPANDED
    extra: dict[str, Any] = {
        "lossless": pcm or codec in _LOSSLESS,
        "has_cover": info.cover is not None,
    }
    known = {"sample_rate": audio.sample_rate, "channels": audio.channels, "container": container}
    extra.update({key: value for key, value in known.items() if value is not None})
    extra.update({key: tags[key] for key in _EXTRA_TAGS if key in tags})
    flag = _FLAGS.get(tags.get("compilation", "").lower())
    if flag is not None:
        extra["compilation"] = flag
    return extra


# --------------------------------------------------------------------------- wrong character sets

# The characters Windows-1252 puts where Latin-1 has control codes: programs that "read as
# Latin-1" usually read as this.
_CP1252_BYTES = {
    bytes([byte]).decode("cp1252"): byte
    for byte in range(0x80, 0xA0)
    if byte not in (0x81, 0x8D, 0x8F, 0x90, 0x9D)
}

# Scripts a repaired UTF-8 text may contain. A chance match of accented Latin text with the
# UTF-8 byte pattern lands almost always outside them.
_PLAUSIBLE = (
    (0x00A0, 0x024F),  # Latin
    (0x0370, 0x05FF),  # Greek, Cyrillic, Armenian, Hebrew
    (0x0600, 0x06FF),  # Arabic
    (0x0750, 0x077F),
    (0x2000, 0x206F),  # punctuation
    (0x20A0, 0x214F),  # currency and letter-like signs
    (0x3000, 0x30FF),  # CJK punctuation and kana
    (0x4E00, 0x9FFF),  # CJK
    (0xAC00, 0xD7AF),  # Hangul
)

# Letters that almost every Arabic phrase has: alef (bare), lam, meem, noon, waw, yeh.
_COMMON_ARABIC = frozenset("\u0627\u0644\u0645\u0646\u0648\u064a")


def suggest_tag_text(text: str) -> str | None:
    """The text a tag was meant to hold, when it was surely read in the wrong character set.

    Repairs UTF-8 read as Latin-1 (or Windows-1252), and Windows-1256 (Arabic) read the same
    way, as old MP3 files often show it. None when the text looks right or there is doubt:
    accented French, German, Spanish, Turkish or Portuguese is never touched.
    """
    if text.isascii():
        return None
    data = _original_bytes(text)
    if data is None:
        return None
    return _from_utf8(data) or _from_cp1256(data)


def _original_bytes(text: str) -> bytes | None:
    """The bytes a Latin-1 or Windows-1252 reader made ``text`` from; None if it cannot be."""
    data = bytearray()
    for char in text:
        byte = _CP1252_BYTES.get(char, ord(char))
        if byte > 0xFF:
            return None
        data.append(byte)
    return bytes(data)


def _from_utf8(data: bytes) -> str | None:
    try:
        repaired = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    plausible = all(
        c.isascii() or any(low <= ord(c) <= high for low, high in _PLAUSIBLE) for c in repaired
    )
    return repaired if plausible and repaired.isprintable() else None


def _from_cp1256(data: bytes) -> str | None:
    """Arabic only when the result reads like Arabic words, never a mix of both alphabets.

    Accented Latin words keep their plain letters beside the accented ones, so they would
    come out half Arabic: that is what tells them apart.
    """
    repaired = data.decode("cp1256")
    words = "".join(c if _is_letter(c) else " " for c in repaired).split()
    arabic = [word for word in words if any(_is_arabic(c) for c in word)]
    if not all(_is_arabic(c) or unicodedata.combining(c) for word in arabic for c in word):
        return None
    if any(not c.isascii() and not _is_arabic(c) for word in words for c in word if c.isalpha()):
        return None
    if not any(len(word) >= 3 and _COMMON_ARABIC & set(word) for word in arabic):
        return None
    return None if re.search(r"(.)\1\1", "".join(arabic)) else repaired


def _is_letter(char: str) -> bool:
    return char.isalpha() or unicodedata.combining(char) != 0


def _is_arabic(char: str) -> bool:
    return "\u0600" <= char <= "\u06ff" or "\u0750" <= char <= "\u077f"
