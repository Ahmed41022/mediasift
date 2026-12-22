"""The tags inside sound files: list what a file holds, and write MP3 and FLAC tags.

Two halves that do not use each other's reading code, because one has to prove the other:

* ``look_inside`` takes a file apart and lists everything in it besides the sound. For MP3 and
  FLAC it also hashes every byte outside the tag block. Whatever it does not understand
  completely raises ``Strange``: a tag that cannot be listed cannot be proven kept.
* ``rewrite`` writes a copy of an MP3 or FLAC file with some tags changed. In both formats the
  tags are a block of their own in front of the sound, so every other byte is copied as it is:
  the sound with its header for length and gapless playback, and in an MP3 whatever tags are at
  the end. In the block itself, everything but the changed tags is kept as raw bytes and in
  order. The caller has to compare the two files: nothing here trusts the writer.

Text is written as each version of the format wants it: ID3v2.3 in Latin-1 when plain ASCII
and in UTF-16 otherwise, ID3v2.4 and FLAC in UTF-8. An MP3 without a tag gets ID3v2.3, which
every player reads. An ID3v1 tag, which has no character set, takes the new text when Latin-1
can hold it; otherwise its field is blanked, so that it never contradicts the other tag.

Only open files come in here, and only the standard library is used.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import BinaryIO

Check = Callable[[], None]
"""Called between pieces of a long read or write; raises to stop it."""

Fact = tuple[str, str]
"""One thing stored in a file besides its sound: its name in the format, and its content."""

WRITTEN = frozenset({"mp3", "flac"})
"""The containers ``rewrite`` writes."""

_CHUNK = 1024 * 1024
_MAX_TAG = 64 * 1024 * 1024
"""Largest tag read into memory. A tag with several big covers has a tenth of it."""


class Strange(ValueError):
    """The file is written in a way that is not understood completely."""


class CannotHold(ValueError):
    """The format has no way to store the new text of a tag."""


@dataclass(frozen=True, slots=True)
class Edit:
    """New text for one tag, None to remove it.

    ``name`` is MediaSift's name of the field, ``key`` the name ffprobe has for the tag that
    holds it in this file ("album_artist", or "albumartist" for one of the user's own).
    """

    name: str
    key: str
    text: str | None


@dataclass(frozen=True, slots=True)
class Inside:
    """What a file holds besides sound, taken from its own bytes.

    ``facts`` are in the order of the file and with repetitions. For MP3 and FLAC, ``outside``
    is the hash of every byte outside the tag block (and the ID3v1 tag, which is ``id3v1``),
    and ``others`` are the other tags at the end, with the fields each of them holds.
    """

    container: str
    facts: tuple[Fact, ...]
    outside: str | None = None
    id3_version: int | None = None
    id3v1: bytes | None = None
    others: tuple[tuple[str, frozenset[str]], ...] = ()
    brand: str | None = None
    text_tracks: int = 0

    @property
    def id3v1_only(self) -> bool:
        """True when players show the ID3v1 tag, because the other one has no text or is
        missing. Its text then has to go into the new tag, or it would be hidden."""
        return self.id3v1 is not None and not any(
            name[0] == "T" or name == "COMM" for name, _content in self.facts
        )


def look_inside(file: BinaryIO, container: str, check: Check = lambda: None) -> Inside:
    """Take a file apart. Raises ``Strange`` for anything not understood completely."""
    try:
        if container == "mp3":
            return _inside_mp3(file, check)
        if container == "flac":
            return _inside_flac(file, check)
        return _inside_mp4(file) if container == "mp4" else _inside_ogg(file)
    except (Strange, CannotHold):
        raise
    except (struct.error, ValueError, IndexError) as exc:
        raise Strange("its tags are damaged") from exc


def rewrite(
    source: BinaryIO,
    target: BinaryIO,
    container: str,
    edits: Sequence[Edit],
    check: Check = lambda: None,
) -> None:
    """Write ``source`` to ``target`` with the edited tags and every other byte as it was.

    Raises ``Strange``, and ``CannotHold`` when the format cannot store a text.
    """
    try:
        pieces = (_mp3_pieces if container == "mp3" else _flac_pieces)(source, edits)
    except (Strange, CannotHold):
        raise
    except (struct.error, ValueError, IndexError) as exc:
        raise Strange("its tags are damaged") from exc
    for piece in pieces:
        if isinstance(piece, bytes):
            target.write(piece)
            continue
        for chunk in _chunks(source, piece.start, piece.stop, check):
            target.write(chunk)


# --- reading --------------------------------------------------------------------------


def _exactly(file: BinaryIO, size: int) -> bytes:
    if size > _MAX_TAG:
        raise Strange("its tags are too large")
    data = file.read(size)
    if len(data) != size:
        raise Strange("it ends in the middle of its tags")
    return data


def _exactly_at(file: BinaryIO, at: int, size: int) -> bytes:
    file.seek(at)
    return _exactly(file, size)


def _chunks(file: BinaryIO, start: int, stop: int, check: Check) -> Iterator[bytes]:
    file.seek(start)
    left = stop - start
    while left > 0:
        check()
        chunk = file.read(min(left, _CHUNK))
        if not chunk:
            raise Strange("it became shorter while it was read")
        left -= len(chunk)
        yield chunk


def _hash_between(file: BinaryIO, start: int, stop: int, check: Check) -> str:
    digest = hashlib.sha256()
    for chunk in _chunks(file, start, stop, check):
        digest.update(chunk)
    return digest.hexdigest()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- which tag is meant ---------------------------------------------------------------

_DATE_FRAMES = ("tdrc", "tyer", "tdat", "time")
_ID3_NAMES: Mapping[str, tuple[str, ...]] = {
    "artist": ("tpe1",),
    "album": ("talb",),
    "title": ("tit2",),
    "track": ("trck",),
    "album_artist": ("tpe2",),
    "disc": ("tpos",),
    "tpos": ("tpos",),
    "genre": ("tcon",),
    "date": _DATE_FRAMES,
    "tdrc": _DATE_FRAMES,
    "tyer": _DATE_FRAMES,
}
_MP4_NAMES: Mapping[str, tuple[str, ...]] = {
    "artist": ("\xa9art",),
    "album": ("\xa9alb",),
    "title": ("\xa9nam",),
    "track": ("trkn",),
    "album_artist": ("aart",),
    "disc": ("disk",),
    "genre": ("\xa9gen", "gnre"),
    "date": ("\xa9day",),
}
_VORBIS_NAMES: Mapping[str, str] = {
    "album_artist": "albumartist",
    "track": "tracknumber",
    "disc": "discnumber",
}
_OTHER_NAMES: Mapping[str, str] = {
    "artist": "artist",
    "album": "album",
    "title": "title",
    "track": "track",
    "tracknumber": "track",
    "album artist": "album_artist",
    "albumartist": "album_artist",
    "album_artist": "album_artist",
    "disc": "disc",
    "discnumber": "disc",
    "genre": "genre",
    "year": "date",
    "date": "date",
}
"""What an APE tag calls MediaSift's fields."""


def raw_names(container: str, key: str) -> frozenset[str]:
    """The names, in small letters, of the ``facts`` that the tag ``key`` consists of."""
    key = key.lower()
    if container == "mp3":
        return frozenset({*_ID3_NAMES.get(key, ()), f"txxx:{key}"})
    if container == "mp4":
        return frozenset(_MP4_NAMES.get(key, ()))
    return frozenset({key, _VORBIS_NAMES.get(key, key)})


# --- looking inside an MP3 ------------------------------------------------------------
#
# An ID3v2 tag, the sound (its first frame may be a header), then perhaps other tags, the
# last of them an ID3v1 tag.

_FRAME_ID = re.compile(rb"[A-Z][A-Z0-9]{3}")
_ID3_TEXT = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}
_V1_SIZE = 128


def _inside_mp3(file: BinaryIO, check: Check) -> Inside:
    version, facts, start = _walk_id3(file)
    end = file.seek(0, os.SEEK_END)
    id3v1 = None
    if end - start >= _V1_SIZE:
        last = _exactly_at(file, end - _V1_SIZE, _V1_SIZE)
        id3v1 = last if last[:3] == b"TAG" else None
    if id3v1 is not None:
        end -= _V1_SIZE
    others = tuple(_end_tags(file, start, end))
    outside = _hash_between(file, start, end, check)
    return Inside("mp3", facts, outside, version, id3v1, others)


def _walk_id3(file: BinaryIO) -> tuple[int | None, tuple[Fact, ...], int]:
    """The version and the frames of the ID3v2 tag, and where the bytes after it start."""
    file.seek(0)
    head = file.read(10)
    if head[:3] != b"ID3":
        return None, (), 0
    version = _known_id3(head)
    at, end = 10, 10 + _from_syncsafe(head[6:10])
    facts = []
    while at < end:
        frame = _exactly_at(file, at, min(10, end - at))
        if not frame[0]:
            break
        if not _FRAME_ID.fullmatch(frame[:4]):
            raise Strange("its ID3 tag has something in it that is not a frame")
        if len(frame) < 10 or frame[9]:
            raise Strange("its ID3 tag has a damaged, compressed or encrypted frame")
        size = struct.unpack(">I", frame[4:8])[0] if version == 3 else _from_syncsafe(frame[4:8])
        at += 10 + size
        if at > end:
            raise Strange("its ID3 tag has a frame that is cut off")
        content = _exactly(file, size)
        facts.append((_frame_name(frame[:4], content), _digest(frame + content)))
    if any(_exactly_at(file, at, end - at)):
        raise Strange("its ID3 tag has something behind its frames")
    after = file.read(8)
    if after[:3] == b"ID3" or after == b"APETAGEX":
        raise Strange("it has two tags in front of its sound")
    return version, tuple(facts), end


def _known_id3(head: bytes) -> int:
    version, flags = head[3], head[5]
    if version not in (3, 4):
        raise Strange(f"it has an old ID3v2.{version} tag")
    if flags & 0x80:
        raise Strange('its ID3 tag is written in the old "unsynchronised" way')
    if flags:
        raise Strange("its ID3 tag has an extended header or a footer")
    return version


def _from_syncsafe(data: bytes) -> int:
    """Four bytes of seven bits each, so that a size never looks like the start of sound."""
    size = 0
    for byte in data:
        if byte & 0x80:
            raise Strange("its ID3 tag has a wrong size")
        size = size << 7 | byte
    return size


def _frame_name(name: bytes, content: bytes) -> str:
    """The name of a frame; a user's own tag (TXXX) goes by its description."""
    if name != b"TXXX" or not content:
        return name.decode("ascii")
    return f"TXXX:{_id3_text(content[0], _described(content)[0])}"


def _described(content: bytes) -> tuple[bytes, bytes]:
    """The description of a TXXX frame and its text, both undecoded."""
    width = 2 if content[0] in (1, 2) else 1
    for at in range(1, len(content) - width + 1, width):
        if not any(content[at : at + width]):
            return content[1:at], content[at + width :]
    raise Strange("its ID3 tag has a frame without an end")


def _id3_text(encoding: int, data: bytes) -> str:
    if encoding not in _ID3_TEXT:
        raise Strange("its ID3 tag has text in an unknown character set")
    return data.decode(_ID3_TEXT[encoding]).replace("\ufeff", "")


_LONG_V1_FIELDS = frozenset({"title", "artist", "album", "genre"})
_LONGEST_WORDS = 11 + 5100 + 9


def _end_tags(file: BinaryIO, start: int, end: int) -> Iterator[tuple[str, frozenset[str]]]:
    """The other tags between the sound and the ID3v1 tag, the last first. They are kept as
    they are; what matters is which fields they hold."""
    while end - start >= 32:
        tail = _exactly_at(file, end - 32, 32)
        if tail[:8] == b"APETAGEX":
            end, fields = _ape_tag(file, start, end, tail)
            yield "an APE tag", fields
        elif tail[-9:] == b"LYRICS200":
            end, fields = _lyrics_tag(file, start, end, tail)
            yield "a Lyrics3 tag", fields
        elif end - start >= 227 and _exactly_at(file, end - 227, 4) == b"TAG+":
            end -= 227
            yield "a long ID3v1 tag", _LONG_V1_FIELDS
        elif end - start >= _V1_SIZE and _exactly_at(file, end - _V1_SIZE, 3) == b"TAG":
            end -= _V1_SIZE
            yield "a second ID3v1 tag", _LONG_V1_FIELDS | {"date", "track"}
        elif tail[-9:] == b"LYRICSEND":  # the first version, with words only and no size
            words = _exactly_at(
                file, max(start, end - _LONGEST_WORDS), min(end - start, _LONGEST_WORDS)
            )
            if b"LYRICSBEGIN" not in words:
                raise Strange("it has a damaged Lyrics3 tag")
            end -= len(words) - words.rindex(b"LYRICSBEGIN")
        elif tail[-10:-7] == b"3DI":
            raise Strange("it has a second ID3v2 tag at its end")
        else:
            return


def _ape_tag(file: BinaryIO, start: int, end: int, footer: bytes) -> tuple[int, frozenset[str]]:
    size, count, flags = struct.unpack("<III", footer[12:24])
    first = end - size
    if not 32 <= size <= end - start:
        raise Strange("it has a damaged APE tag")
    items = _exactly_at(file, first, size - 32)
    at, names = 0, set()
    for _ in range(count):
        (length,) = struct.unpack("<I", items[at : at + 4])
        name_end = items.index(b"\0", at + 8)
        names.add(items[at + 8 : name_end].decode("ascii").lower())
        at = name_end + 1 + length
    if at != len(items):
        raise Strange("it has a damaged APE tag")
    if flags & 1 << 31:  # it has a header too, of the same size as the footer
        first -= 32
        if first < start or _exactly_at(file, first, 8) != b"APETAGEX":
            raise Strange("it has a damaged APE tag")
    return first, frozenset(_OTHER_NAMES[name] for name in names if name in _OTHER_NAMES)


_LYRICS_FIELDS = {b"ETT": "title", b"EAR": "artist", b"EAL": "album"}


def _lyrics_tag(file: BinaryIO, start: int, end: int, tail: bytes) -> tuple[int, frozenset[str]]:
    digits = tail[-15:-9]
    first = end - 15 - int(digits) if digits.isdigit() else -1
    if first < start:
        raise Strange("it has a damaged Lyrics3 tag")
    body = _exactly_at(file, first, end - 15 - first)
    at, names = 11, set()
    while at < len(body):
        digits = body[at + 3 : at + 8]
        if not digits.isdigit():
            raise Strange("it has a damaged Lyrics3 tag")
        names.add(body[at : at + 3])
        at += 8 + int(digits)
    if body[:11] != b"LYRICSBEGIN" or at != len(body):
        raise Strange("it has a damaged Lyrics3 tag")
    return first, frozenset(text for name, text in _LYRICS_FIELDS.items() if name in names)


# --- looking inside a FLAC file -------------------------------------------------------

_FLAC_INFO, _FLAC_COMMENTS = 0, 4
_MAX_BLOCK = 0xFFFFFF


def _inside_flac(file: BinaryIO, check: Check) -> Inside:
    """Its blocks and comments one by one, and the sound after them."""
    _expect_flac(_exactly_at(file, 0, 4))
    facts: list[Fact] = []
    last, comments = False, 0
    while not last:
        head = _exactly(file, 4)
        last, kind = head[0] >= 0x80, head[0] & 0x7F
        block = _exactly(file, int.from_bytes(head[1:4], "big"))
        if kind == _FLAC_COMMENTS:
            comments += 1
            vendor, entries = _vorbis_block(block)
            facts.append(("vendor", _digest(vendor)))
            facts.extend((_comment_name(entry), _digest(entry)) for entry in entries)
        else:
            facts.append((f"FLAC block {kind}", _digest(block)))
    if comments > 1 or facts[0][0] != f"FLAC block {_FLAC_INFO}":
        raise Strange("its FLAC blocks are not as they should be")
    start = file.tell()
    end = file.seek(0, os.SEEK_END)
    if end - start >= _V1_SIZE and _exactly_at(file, end - _V1_SIZE, 3) == b"TAG":
        raise Strange("it also has an ID3 tag at its end")
    others = tuple(_end_tags(file, start, end))
    return Inside("flac", tuple(facts), _hash_between(file, start, end, check), others=others)


def _expect_flac(mark: bytes) -> None:
    if mark[:3] == b"ID3":
        raise Strange("it has an ID3 tag in front, which does not belong in a FLAC file")
    if mark != b"fLaC":
        raise Strange("it does not start like a FLAC file")


def _vorbis_block(block: bytes) -> tuple[bytes, list[bytes]]:
    """The vendor text and the comments, undecoded."""
    entries = []
    vendor, at = _sized(block, 0)
    (count,) = struct.unpack("<I", block[at : at + 4])
    at += 4
    for _ in range(count):
        entry, at = _sized(block, at)
        entries.append(entry)
    if at != len(block):
        raise Strange("it has something behind its comments")
    return vendor, entries


def _sized(data: bytes, at: int) -> tuple[bytes, int]:
    (size,) = struct.unpack("<I", data[at : at + 4])
    text = data[at + 4 : at + 4 + size]
    if len(text) != size:
        raise Strange("its comments are cut off")
    return text, at + 4 + size


def _comment_name(entry: bytes) -> str:
    return entry.partition(b"=")[0].decode("ascii", "backslashreplace").upper()


# --- writing an MP3 -------------------------------------------------------------------

_Piece = bytes | range
"""Bytes of its own, or where to copy them from in the source."""


@dataclass(frozen=True, slots=True)
class _Frame:
    name: str
    raw: bytes


@dataclass(slots=True)
class _Tag:
    """An ID3v2 tag as the writer sees it: raw frames in order."""

    version: int = 3
    revision: int = 0
    frames: list[_Frame] = field(default_factory=list)
    padding: int = 0
    size: int = 0


def _mp3_pieces(source: BinaryIO, edits: Sequence[Edit]) -> list[_Piece]:
    tag = _parse_id3(source)
    end = source.seek(0, os.SEEK_END)
    id3v1 = b""
    if end - tag.size >= _V1_SIZE:
        id3v1 = _exactly_at(source, end - _V1_SIZE, _V1_SIZE)
        id3v1 = id3v1 if id3v1[:3] == b"TAG" else b""
    if id3v1 and not any(frame.name[0] == "T" or frame.name == "COMM" for frame in tag.frames):
        tag.frames.extend(_frames_of_id3v1(id3v1, tag.version))
    for edit in edits:
        tag.frames = _edited_frames(tag.frames, edit, tag.version)
    body = b"".join(frame.raw for frame in tag.frames)
    head = _build_id3(tag, body) if body else b""
    return [head, range(tag.size, end - len(id3v1)), _edited_id3v1(id3v1, edits)]


def _build_id3(tag: _Tag, body: bytes) -> bytes:
    size = _to_syncsafe(len(body) + tag.padding)
    return b"ID3" + bytes([tag.version, tag.revision, 0]) + size + body + bytes(tag.padding)


def _to_syncsafe(size: int) -> bytes:
    if size >= 1 << 28:
        raise Strange("its tags are too large")
    return bytes(size >> shift & 0x7F for shift in (21, 14, 7, 0))


def _parse_id3(source: BinaryIO) -> _Tag:
    source.seek(0)
    head = source.read(10)
    if head[:3] != b"ID3":
        return _Tag()
    version = _known_id3(head)
    body = _exactly(source, head[6] << 21 | head[7] << 14 | head[8] << 7 | head[9])
    frames, at = [], 0
    while at < len(body) and body[at]:
        size = int.from_bytes(body[at + 4 : at + 8], "big")
        if version == 4:
            size = sum((size >> 8 * n & 0x7F) << 7 * n for n in range(4))
        raw = body[at : at + 10 + size]
        if len(raw) != 10 + size or raw[9]:
            raise Strange("its ID3 tag has a damaged, compressed or encrypted frame")
        frames.append(_Frame(_frame_name(raw[:4], raw[10:]), raw))
        at += len(raw)
    return _Tag(version, head[4], frames, len(body) - at, 10 + len(body))


def _edited_frames(frames: list[_Frame], edit: Edit, version: int) -> list[_Frame]:
    """The new frames where the first old one was, or at the end; other old ones go."""
    names = raw_names("mp3", edit.key)
    old = [at for at, frame in enumerate(frames) if frame.name.lower() in names]
    kept = [frame for frame in frames if frame.name.lower() not in names]
    new = [] if edit.text is None else _new_frames(edit, version, [frames[at] for at in old])
    at = old[0] if old else len(kept)
    return [*kept[:at], *new, *kept[at:]]


def _new_frames(edit: Edit, version: int, old: list[_Frame]) -> list[_Frame]:
    text = edit.text or ""
    standard = _ID3_NAMES.get(edit.key.lower())
    own = next((frame.name for frame in old if frame.name.startswith("TXXX:")), None)
    if own is not None and all(frame.name.startswith("TXXX:") for frame in old):
        return [_frame(version, "TXXX", own[5:], text)]
    if standard is None:
        return [_frame(version, "TXXX", edit.key, text)]
    if standard is _DATE_FRAMES:
        return _date_frames(version, text)
    return [_frame(version, standard[0].upper(), text)]


_DATE_3 = re.compile(r"(\d{4})(?:-(\d\d)-(\d\d)(?: (\d\d):(\d\d))?)?", re.ASCII)
_DATE_4 = re.compile(r"\d{4}(-\d\d(-\d\d([T ]\d\d(:\d\d(:\d\d)?)?)?)?)?", re.ASCII)


def _date_frames(version: int, text: str) -> list[_Frame]:
    """ID3v2.3 has the year, the day and the time apart. A day or time that the new text does
    not have would contradict it, so only what the text says is written."""
    if version == 4:
        if not _DATE_4.fullmatch(text):
            raise CannotHold("a date in an ID3v2.4 tag must be like 1969, 1969-07 or 1969-07-21")
        return [_frame(4, "TDRC", text)]
    parts = _DATE_3.fullmatch(text)
    if parts is None:
        raise CannotHold("a date in an ID3v2.3 tag must be like 1969 or 1969-07-21")
    year, month, day, hour, minute = parts.groups()
    frames = [_frame(3, "TYER", year)]
    if month is not None:
        frames.append(_frame(3, "TDAT", day + month))
    if hour is not None:
        frames.append(_frame(3, "TIME", hour + minute))
    return frames


def _frame(version: int, name: str, *texts: str, language: bytes = b"") -> _Frame:
    """A text frame; ``texts`` are a description and the text where a frame has both."""
    encoding, encoded = _encoded(version, texts)
    content = bytes([encoding]) + language + encoded
    size = _to_syncsafe(len(content)) if version == 4 else struct.pack(">I", len(content))
    raw = name.encode("ascii") + size + b"\0\0" + content
    return _Frame(f"TXXX:{texts[0]}" if name == "TXXX" else name, raw)


def _encoded(version: int, texts: Iterable[str]) -> tuple[int, bytes]:
    texts = tuple(texts)
    if version == 4:
        return 3, "\0".join(texts).encode("utf-8")
    if all(text.isascii() for text in texts):
        return 0, "\0".join(texts).encode("latin-1")
    return 1, b"\0\0".join(b"\xff\xfe" + text.encode("utf-16-le") for text in texts)


# --- the ID3v1 tag --------------------------------------------------------------------

_V1_TEXTS = {"title": (3, 33), "artist": (33, 63), "album": (63, 93), "date": (93, 97)}
_V1_COMMENT = (97, 127)
_V1_TRACK, _V1_GENRE = 126, 127
_NO_GENRE = 255
_LAST_GENRE = 191
"""The names from 80 on came later and are not known to every program; the number is kept."""
ID3V1_FRAMES = frozenset({"TIT2", "TPE1", "TALB", "TRCK", "TYER", "TDRC", "TCON", "COMM"})
"""Frames that the text of an ID3v1 tag becomes, when it is a file's only tag."""
_GENRE_NAMES = (
    "blues|classic rock|country|dance|disco|funk|grunge|hip-hop|jazz|metal|new age|"
    "oldies|other|pop|r&b|rap|reggae|rock|techno|industrial|alternative|ska|"
    "death metal|pranks|soundtrack|euro-techno|ambient|trip-hop|vocal|jazz+funk|"
    "fusion|trance|classical|instrumental|acid|house|game|sound clip|gospel|noise|"
    "alternrock|bass|soul|punk|space|meditative|instrumental pop|instrumental rock|"
    "ethnic|gothic|darkwave|techno-industrial|electronic|pop-folk|eurodance|dream|"
    "southern rock|comedy|cult|gangsta|top 40|christian rap|pop/funk|jungle|"
    "native american|cabaret|new wave|psychadelic|rave|showtunes|trailer|lo-fi|"
    "tribal|acid punk|acid jazz|polka|retro|musical|rock & roll|hard rock"
)
_GENRES = tuple(_GENRE_NAMES.split("|"))


def _has_track(tag: bytes) -> bool:
    """ID3v1.1 keeps the track number in the last byte of the comment."""
    return tag[_V1_TRACK - 1] == 0


def id3v1_texts(tag: bytes) -> dict[str, str]:
    """What an ID3v1 tag says, by the names ffprobe has for it.

    It has no character set. What is not UTF-8 is taken as Latin-1, as players do: old Arabic
    text stays as garbled as it was, but whole, so that it can still be repaired.
    """
    found = {}
    for name, (start, stop) in {**_V1_TEXTS, "comment": _V1_COMMENT}.items():
        data = tag[start:stop].split(b"\0")[0].strip()
        try:
            found[name] = data.decode("utf-8")
        except UnicodeDecodeError:
            found[name] = data.decode("latin-1")
    if _has_track(tag) and tag[_V1_TRACK]:
        found["track"] = str(tag[_V1_TRACK])
    if tag[_V1_GENRE] < len(_GENRES):
        found["genre"] = _GENRES[tag[_V1_GENRE]]
    return {name: text for name, text in found.items() if text}


def _frames_of_id3v1(tag: bytes, version: int) -> list[_Frame]:
    """Its text as frames of a new tag, which players will show instead of it."""
    names = {"title": "TIT2", "artist": "TPE1", "album": "TALB", "track": "TRCK"}
    names["date"] = "TDRC" if version == 4 else "TYER"
    texts = id3v1_texts(tag)
    frames = [_frame(version, name, texts[key]) for key, name in names.items() if key in texts]
    number = tag[_V1_GENRE]
    if number <= _LAST_GENRE:
        frames.append(_frame(version, "TCON", str(number) if version == 4 else f"({number})"))
    if "comment" in texts:
        frames.append(_frame(version, "COMM", "", texts["comment"], language=b"XXX"))
    return frames


def _edited_id3v1(tag: bytes, edits: Sequence[Edit]) -> bytes:
    if not tag:
        return tag
    new = bytearray(tag)
    for edit in edits:
        for (start, stop), content in _id3v1_field(tag, edit):
            new[start:stop] = content.ljust(stop - start, b"\0")
    return bytes(new)


def _id3v1_field(tag: bytes, edit: Edit) -> Iterator[tuple[tuple[int, int], bytes]]:
    """Where an edited field is, and its new content, empty to blank it.

    Text longer than the field is cut, as every ID3v1 tag does.
    """
    text = edit.text or ""
    if edit.name in _V1_TEXTS:
        start, stop = _V1_TEXTS[edit.name]
        yield (start, stop), _latin(text)[: stop - start]
    elif edit.name == "track" and _has_track(tag):
        number = re.match(r"\d+", text, re.ASCII)
        fits = number is not None and 0 < int(number[0]) < 256
        yield (_V1_TRACK, _V1_TRACK + 1), bytes([int(number[0])]) if number and fits else b""
    elif edit.name == "genre":
        known = text.lower() in _GENRES
        yield (
            (_V1_GENRE, _V1_GENRE + 1),
            bytes([_GENRES.index(text.lower()) if known else _NO_GENRE]),
        )


def _latin(text: str) -> bytes:
    try:
        return text.encode("latin-1")
    except UnicodeEncodeError:
        return b""


def id3v1_agrees(before: bytes | None, after: bytes | None, edits: Sequence[Edit]) -> bool:
    """The proof for the ID3v1 tag: edited fields are blank or say (the start of) the new
    text, and every other byte is as it was."""
    if before is None or after is None:
        return before is after
    names = {edit.name: edit.text or "" for edit in edits}
    free: set[int] = set()
    for name, (start, stop) in _V1_TEXTS.items():
        if name in names:
            free.update(range(start, stop))
            written = after[start:stop].rstrip(b"\0")
            if written and not names[name].startswith(written.decode("latin-1")):
                return False
    if "track" in names and before[_V1_TRACK - 1] == 0:
        free.add(_V1_TRACK)
        number = str(after[_V1_TRACK])
        if after[_V1_TRACK] and re.split(r"\D", names["track"])[0].lstrip("0") != number:
            return False
    if "genre" in names:
        free.add(_V1_GENRE)
        genre = after[_V1_GENRE]
        if genre != _NO_GENRE and names["genre"].lower() != _GENRES[genre]:
            return False
    return len(after) == len(before) and all(
        at in free or old == new for at, (old, new) in enumerate(zip(before, after, strict=True))
    )


# --- writing a FLAC file --------------------------------------------------------------


def _flac_pieces(source: BinaryIO, edits: Sequence[Edit]) -> list[_Piece]:
    """Only the block of comments is new; every other one is copied, in the old order."""
    end = source.seek(0, os.SEEK_END)
    _expect_flac(_exactly_at(source, 0, 4))
    blocks: list[tuple[int, _Piece]] = []
    at, flag = 4, 0
    while not flag:
        source.seek(at)
        (head,) = struct.unpack(">I", _exactly(source, 4))
        flag, kind, size = head >> 31, head >> 24 & 0x7F, head & _MAX_BLOCK
        if at + 4 + size > end:
            raise Strange("it ends in the middle of its tags")
        blocks.append((kind, range(at + 4, at + 4 + size)))
        at += 4 + size
    places = [n for n, (kind, _data) in enumerate(blocks) if kind == _FLAC_COMMENTS]
    if places:
        old = blocks[places[0]][1]
        assert isinstance(old, range)
        block = _exactly_at(source, old.start, len(old))
        blocks[places[0]] = (_FLAC_COMMENTS, _edited_comments(block, edits))
    else:
        blocks.insert(1, (_FLAC_COMMENTS, _edited_comments(bytes(8), edits)))
    pieces: list[_Piece] = [b"fLaC"]
    for number, (kind, data) in enumerate(blocks, 1):
        if len(data) > _MAX_BLOCK:
            raise Strange("its tags are too large")
        kind |= 0x80 if number == len(blocks) else 0
        pieces += [bytes([kind]) + len(data).to_bytes(3, "big"), data]
    return [*pieces, range(at, end)]


def _edited_comments(block: bytes, edits: Sequence[Edit]) -> bytes:
    vendor, entries = _vorbis_block(block)
    for edit in edits:
        entries = _edited_entries(entries, edit)
    listed = [len(vendor).to_bytes(4, "little"), vendor, len(entries).to_bytes(4, "little")]
    for entry in entries:
        listed += [len(entry).to_bytes(4, "little"), entry]
    return b"".join(listed)


def _edited_entries(entries: list[bytes], edit: Edit) -> list[bytes]:
    """The new comment where the first old one was, under the same name; the others go."""
    names = raw_names("flac", edit.key)
    old = [at for at, entry in enumerate(entries) if _comment_name(entry).lower() in names]
    kept = [entry for entry in entries if _comment_name(entry).lower() not in names]
    at = old[0] if old else len(kept)
    if edit.text is None:
        return kept
    key = edit.key.lower()
    name = entries[at].partition(b"=")[0] if old else _VORBIS_NAMES.get(key, key).upper().encode()
    return [*kept[:at], name + b"=" + edit.text.encode("utf-8"), *kept[at:]]


# --- looking inside an Ogg file -------------------------------------------------------


def _inside_ogg(file: BinaryIO) -> Inside:
    """The headers of the only stream, and where its sound ends."""
    file.seek(0)
    packets: list[bytes] = []
    partial, length = b"", -1
    streams = 0
    while head := file.read(27):
        if len(head) < 27 or head[:4] != b"OggS":
            raise Strange("it has something in it that is not Ogg")
        streams += bool(head[5] & 2)
        if streams != 1:
            raise Strange("it holds more than one Ogg stream")
        (granule,) = struct.unpack("<q", head[6:14])
        length = granule if granule >= 0 else length
        sizes = _exactly(file, head[26])
        if len(packets) >= 3:
            file.seek(sum(sizes), os.SEEK_CUR)
            continue
        for size in sizes:
            partial += _exactly(file, size)
            if size < 255:
                packets.append(partial)
                partial = b""
    if len(packets) < 2:
        raise Strange("its headers are missing")
    vorbis = packets[1].startswith(b"\x03vorbis")
    if not vorbis and not packets[1].startswith(b"OpusTags"):
        raise Strange("it is neither Vorbis nor Opus")
    comments, rest = _vorbis_comments(packets[1][7 if vorbis else 8 :])
    if any(rest.strip(b"\0")) and not vorbis:
        raise Strange("it has data behind its comments, which ffmpeg does not keep")
    facts = [*comments, ("sound facts", _digest(packets[0])), ("length", str(length))]
    if vorbis:
        facts.append(("codec setup", _digest(packets[2])))
    return Inside("ogg", tuple(facts))


def _vorbis_comments(data: bytes) -> tuple[list[Fact], bytes]:
    """The comments, their names in capitals, and the bytes behind them."""
    _vendor, at = _sized(data, 0)
    (count,) = struct.unpack("<I", data[at : at + 4])
    at += 4
    facts = []
    for _ in range(count):
        entry, at = _sized(data, at)
        name, _equals, value = entry.decode("utf-8").partition("=")
        facts.append((name.upper(), value))
    return facts, data[at:]


# --- looking inside an MP4 file -------------------------------------------------------
#
# Atoms in atoms. What iTunes stores is in moov/udta/meta/ilst.

_MP4_FILLING = frozenset({"free", "skip", "wide"})


def _inside_mp4(file: BinaryIO) -> Inside:
    facts: list[Fact] = []
    brand, moov = None, None
    end = file.seek(0, os.SEEK_END)
    at = 0
    while at < end:
        file.seek(at)
        name, header, size = _atom_head(file.read(16), end - at)
        if name == "ftyp":
            brand = _exactly_at(file, at + header, 4).decode("latin-1")
            facts.append(("ftyp", brand))
        elif name == "moov":
            if moov is not None:
                raise Strange("it is an unusual MP4 file")
            moov = _exactly_at(file, at + header, size - header)
        elif name not in _MP4_FILLING and name != "mdat":
            facts.append((name, _digest(_exactly_at(file, at, min(size, _MAX_TAG)))))
        at += size
    if moov is None:
        raise Strange("it has no description of its sound")
    texts = 0
    for name, body in _atoms(moov):
        if name == "trak":
            texts += _mp4_track(body, facts)
        elif name == "udta":
            facts.extend(_mp4_user_data(body))
        elif name not in _MP4_FILLING and name not in ("mvhd", "iods"):
            facts.append((name, _digest(body)))
    usable = brand is not None and re.fullmatch(r"[A-Za-z0-9 ]{4}", brand) is not None
    return Inside("mp4", tuple(facts), brand=brand if usable else None, text_tracks=texts)


def _atom_head(head: bytes, room: int) -> tuple[str, int, int]:
    """Name, header size and full size of an atom; ``room`` is what is left for it."""
    size, name = struct.unpack(">I4s", head[:8])
    header = 8
    if size == 1:
        (size,) = struct.unpack(">Q", head[8:16])
        header = 16
    elif size == 0:
        size = room
    if not header <= size <= room:
        raise Strange("it has a damaged MP4 atom")
    return name.decode("latin-1"), header, size


def _atoms(data: bytes) -> Iterator[tuple[str, bytes]]:
    at = 0
    while len(data) - at >= 8:
        name, header, size = _atom_head(data[at : at + 16], len(data) - at)
        yield name, data[at + header : at + size]
        at += size
    if any(data[at:]):
        raise Strange("it has a damaged MP4 atom")


def _mp4_track(body: bytes, facts: list[Fact]) -> int:
    """Note one track. Returns 1 for a text track, which chapters are allowed to be.

    ``media_time`` is the silence an encoder put in front of the sound.
    """
    parts = dict(_atoms(body))
    kind = dict(_atoms(parts.get("mdia", b""))).get("hdlr", b"")[8:12].decode("latin-1")
    if kind in ("text", "sbtl"):
        return 1
    edits = dict(_atoms(parts.get("edts", b""))).get("elst", b"")
    starts = [str(start) for start in _media_times(edits) if start]
    facts.append(("track", f"{kind} {' '.join(starts)}"))
    if "udta" in parts:
        facts.append(("track data", _digest(parts["udta"])))
    return 0


def _media_times(edits: bytes) -> Iterator[int]:
    if not edits:
        return
    count = int.from_bytes(edits[4:8], "big")
    form = ">Qq4x" if edits[0] == 1 else ">Ii4x"
    size = struct.calcsize(form)
    for number in range(count):
        at = 8 + number * size
        yield struct.unpack(form, edits[at : at + size])[1]


def _mp4_user_data(body: bytes) -> Iterator[Fact]:
    # QuickTime allows four zero bytes at the end of this list.
    for name, content in _atoms(body):
        if name == "meta":
            yield from _mp4_meta(content[4:])
        elif name not in _MP4_FILLING and name != "chpl":  # chapters are compared by ffprobe
            yield name, _digest(content)


def _mp4_meta(body: bytes) -> Iterator[Fact]:
    for name, content in _atoms(body):
        if name == "ilst":
            for item, values in _atoms(content):
                yield from _mp4_item(item, values)
        elif name not in _MP4_FILLING and name != "hdlr":
            yield f"meta/{name}", _digest(content)


def _mp4_item(name: str, body: bytes) -> Iterator[Fact]:
    parts = list(_atoms(body))
    if name == "----":
        name = ":".join(
            ["----", *(content[4:].decode("utf-8") for kind, content in parts if kind != "data")]
        )
    for kind, content in parts:
        if kind != "data":
            continue
        value = content[8:]
        if name in ("trkn", "disk"):
            value = value.rstrip(b"\0")
        yield name, value.decode("utf-8") if name.startswith("\xa9") else _digest(value)


__all__: Sequence[str] = [
    "ID3V1_FRAMES",
    "WRITTEN",
    "CannotHold",
    "Check",
    "Edit",
    "Fact",
    "Inside",
    "Strange",
    "id3v1_agrees",
    "id3v1_texts",
    "look_inside",
    "raw_names",
    "rewrite",
]
