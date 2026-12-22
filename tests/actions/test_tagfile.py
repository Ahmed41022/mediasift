"""Taking tag blocks apart and writing them again, on handmade files and without ffmpeg.

The "sound" is a few bytes that look like nothing else. That players read the result as meant
is tested with real songs in ``test_retag_faithful``.
"""

from __future__ import annotations

import io
import struct
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mediasift.actions import tagfile
from mediasift.actions.tagfile import CannotHold, Edit, Inside, Strange
from tests.actions.retag_kit import (
    ape,
    flac,
    flac_comments,
    id3,
    id3v1,
    lyrics3,
    text_frame,
)

SOUND = b"\xff\xfb\x90\x00" + bytes(range(256)) * 3
ARABIC = "فيروز"
TITLE = text_frame("TIT2", "Title", 0)
ARTIST = text_frame("TPE1", "Someone", 0)


def inside(data: bytes, container: str = "mp3") -> Inside:
    return tagfile.look_inside(io.BytesIO(data), container)


def written(data: bytes, *edits: Edit, container: str = "mp3") -> bytes:
    out = io.BytesIO()
    tagfile.rewrite(io.BytesIO(data), out, container, edits)
    return out.getvalue()


def artist(text: str | None) -> Edit:
    return Edit("artist", "artist", text)


def date(text: str | None) -> Edit:
    return Edit("date", "date", text)


# --- MP3 ------------------------------------------------------------------------------

KEPT = [
    ("COMM", b"\0eng\0a comment"),
    ("COMM", b"\1ara\xff\xfe\0\0\xff\xfe" + ARABIC.encode("utf-16-le")),
    ("USLT", b"\0eng\0the words"),
    ("POPM", b"me@example.org\0\xc4\0\0\0\1"),
    ("PRIV", b"WM/MediaClassPrimaryID\0" + bytes(range(256))),
    ("GEOB", b"\0application/x\0name\0what\0" + bytes(300)),
    ("APIC", b"\0image/png\0\3Front\0" + bytes(range(200))),
    ("CHAP", b"ch0\0" + bytes(16) + b"TIT2\0\0\0\4\0\0\0One"),
    ("CTOC", b"toc\0\3\1ch0\0"),
    ("XYZW", b"nobody knows"),
    ("TXXX", b"\0MYKEY\0my value"),
    ("TPE1", b"\0Someone"),  # the artist is edited; a second one goes
    ("TCOM", b"\7not text at all"),
]


@pytest.mark.parametrize("version", [3, 4])
def test_only_the_changed_frame_is_new(version: int) -> None:
    data = id3([TITLE, ARTIST, *KEPT], version, padding=77) + SOUND
    new = text_frame("TPE1", ARABIC, 1 if version == 3 else 3)
    rest = [frame for frame in KEPT if frame[0] != "TPE1"]
    assert written(data, artist(ARABIC)) == id3([TITLE, new, *rest], version, padding=77) + SOUND
    assert written(data, artist(None)) == id3([TITLE, *rest], version, padding=77) + SOUND
    genre = text_frame("TCON", "Tarab", 0 if version == 3 else 3)
    added = written(data, Edit("genre", "genre", "Tarab"))
    assert added == id3([TITLE, ARTIST, *KEPT, genre], version, padding=77) + SOUND


def test_a_tag_is_made_and_an_empty_one_is_not_left() -> None:
    assert written(SOUND, artist("A")) == id3([text_frame("TPE1", "A", 0)]) + SOUND
    assert written(id3([ARTIST]) + SOUND, artist(None)) == SOUND


@pytest.mark.parametrize(
    ("text", "frames"),
    [
        ("2004-05-06 07:08", [("TYER", "2004"), ("TDAT", "0605"), ("TIME", "0708")]),
        ("2011-05-06", [("TYER", "2011"), ("TDAT", "0605")]),
        ("2011", [("TYER", "2011")]),
        (None, []),
    ],
)
def test_the_parts_of_a_date_in_an_old_tag(text: str | None, frames: list[tuple[str, str]]) -> None:
    old = [text_frame("TYER", "2004", 0), TITLE, text_frame("TDAT", "0605", 0)]
    new = [text_frame(name, value, 0) for name, value in frames]
    result = written(id3([*old, text_frame("TIME", "0708", 0)]) + SOUND, date(text))
    assert result == id3([*new, TITLE]) + SOUND


def test_a_date_that_the_version_cannot_hold() -> None:
    for text in ("2011-05", "about 1970", "1970-01-01T10:00", "\u0661\u0669\u0667\u0660"):
        with pytest.raises(CannotHold):
            written(id3([TITLE]) + SOUND, date(text))
    result = written(id3([TITLE, text_frame("TYER", "1999", 3)], 4) + SOUND, date("2011-05"))
    assert result == id3([TITLE, text_frame("TDRC", "2011-05", 3)], 4) + SOUND
    with pytest.raises(CannotHold):
        written(id3([TITLE], 4) + SOUND, date("about 1970"))


def test_a_field_kept_under_a_name_of_its_own_stays_there() -> None:
    old = [text_frame("TXXX", "AlbumArtist\0Many", 0), TITLE]
    result = written(id3(old) + SOUND, Edit("album_artist", "albumartist", ARABIC))
    described = b"\1\xff\xfe" + "AlbumArtist".encode("utf-16-le") + b"\0\0"
    new = ("TXXX", described + b"\xff\xfe" + ARABIC.encode("utf-16-le"))
    assert result == id3([new, TITLE]) + SOUND
    assert inside(result).facts[0][0] == "TXXX:AlbumArtist"


def test_what_is_not_understood_is_refused() -> None:
    good, title = id3([TITLE]), b"TIT2" + bytes([0, 0, 0, 5, 0, 0]) + b"\0abcd"
    cases = {
        "old": id3([], 2) + SOUND,
        "two tags": good + good + SOUND,
        "APE in front": good + ape({"Title": "x"}) + SOUND,
        "unsynchronised": good[:5] + b"\x80" + good[6:] + SOUND,
        "extended header": good[:5] + b"\x40" + good[6:] + SOUND,
        "compressed": raw_tag(title[:9] + b"\x80" + title[10:]) + SOUND,
        "garbage": raw_tag(title + b"garbage in the paddi") + SOUND,
        "behind": raw_tag(title + bytes(12) + b"behind!!") + SOUND,
        "frame too long": raw_tag(title[:7] + b"\6" + title[8:]) + SOUND,
        "tag too long": good[:8] + b"\x7f\x7f" + good[10:] + SOUND,
        "size with a high bit": good[:9] + b"\x80" + good[10:] + SOUND,
        "TXXX without an end": id3([("TXXX", b"\0name")]) + SOUND,
        "TXXX of an unknown kind": id3([("TXXX", b"\7name\0text")]) + SOUND,
        "footer at the end": good + SOUND + b"3DI" + good[3:10],
        "APE size": good + SOUND + ape({"Title": "x"})[:-20] + b"\xff\xff\0\0" + bytes(16),
        "APE items": good + SOUND + ape({"Title": "x"})[:32] + b"\2" + ape({"Title": "x"})[33:],
        "words without a start": good + SOUND + b"la la la LYRICSEND",
        "lyrics": good + SOUND + b"LYRICSBEGIN" + b"000999LYRICS200",
    }
    for name, data in cases.items():
        with pytest.raises(Strange):
            inside(data)
            pytest.fail(name)


def raw_tag(body: bytes) -> bytes:
    return b"ID3\3\0\0\0\0\0" + bytes([len(body)]) + body


# --- the end of an MP3 ----------------------------------------------------------------


def test_the_old_tag_at_the_end_never_contradicts_the_new_one() -> None:
    old = id3v1(b"Title", b"Someone", year=b"1999", genre=17, track=4)
    data = id3([TITLE, ARTIST]) + SOUND + old

    def end(*edits: Edit) -> bytes:
        result = written(data, *edits)
        assert result[:-128].endswith(SOUND)
        assert tagfile.id3v1_agrees(old, result[-128:], edits)
        return result[-128:]

    same = {"year": b"1999", "genre": 17, "track": 4}
    assert end(artist("Björk")) == id3v1(b"Title", "Björk".encode("latin-1"), **same)
    assert end(artist(ARABIC)) == end(artist(None)) == id3v1(b"Title", b"", **same)
    assert end(artist("x" * 40)) == id3v1(b"Title", b"x" * 30, **same)
    assert end(date("2011-05-06"))[93:97] == b"2011" and end(date(None))[93:97] == bytes(4)
    for text, number in {"7": 7, "07/12": 7, "300": 0, "A1": 0, None: 0}.items():
        assert end(Edit("track", "track", text))[126] == number
    for text, number in {"JAZZ": 8, "Tarab": 255, None: 255}.items():
        assert end(Edit("genre", "genre", text))[127] == number
    assert end(Edit("album_artist", "album_artist", "Many")) == old


def test_an_old_tag_that_does_not_agree_is_seen() -> None:
    old = id3v1(b"Title", b"Someone", genre=17, track=4)
    for wrong in (
        id3v1(b"Title", b"Other", genre=17, track=4),  # not the new artist
        id3v1(b"Tytle", b"New", genre=17, track=4),  # another field
        id3v1(b"Title", b"New", genre=18, track=4),
        id3v1(b"Title", b"New", genre=17, track=5),
        None,
    ):
        assert not tagfile.id3v1_agrees(old, wrong, [artist("New")])
    assert not tagfile.id3v1_agrees(old, old, [Edit("track", "track", "5")])
    assert not tagfile.id3v1_agrees(old, old, [Edit("genre", "genre", "Jazz")])


def test_the_text_of_a_lone_old_tag_moves_into_the_new_one() -> None:
    """Players would stop showing it: they look at the end only when there is no other tag."""
    garbled = ARABIC.encode("cp1256")
    old = id3v1(b"Title", garbled, year=b"1999", genre=17, track=4, comment=b"hello")
    result = written(SOUND + old, Edit("title", "title", "New"))
    assert inside(SOUND + old).id3v1_only
    frames = [
        ("TIT2", b"\0New"),
        ("TPE1", b"\1\xff\xfe" + garbled.decode("latin-1").encode("utf-16-le")),
        ("TRCK", b"\0004"),
        ("TYER", b"\0001999"),
        ("TCON", b"\0(17)"),
        ("COMM", b"\0XXX\0hello"),
    ]
    assert result == id3(frames) + SOUND + b"TAG" + b"New".ljust(30, b"\0") + old[33:]


def test_other_tags_at_the_end_are_kept_and_their_fields_known() -> None:
    gain = ape({"REPLAYGAIN_TRACK_GAIN": "-3 dB", "Cover": "x\0y"})
    full = ape({"Artist": "A", "Year": "1999", "Album Artist": ARABIC, "DISCNUMBER": "1"})
    words = lyrics3({"IND": "110", "LYR": "la la", "ETT": "Title"})
    long = b"TAG+" + bytes(223)
    old = id3v1(b"Title", b"Someone")
    head = id3([TITLE])
    for end, others in {
        gain: [("an APE tag", set())],
        gain + old: [("an APE tag", set())],
        gain[32:] + old: [("an APE tag", set())],  # without its header
        full + words + old: [
            ("a Lyrics3 tag", {"title"}),
            ("an APE tag", {"artist", "date", "album_artist", "disc"}),
        ],
        words + full: [
            ("an APE tag", {"artist", "date", "album_artist", "disc"}),
            ("a Lyrics3 tag", {"title"}),
        ],
        long + old: [("a long ID3v1 tag", {"title", "artist", "album", "genre"})],
        old + old: [("a second ID3v1 tag", {"title", "artist", "album", "genre", "date", "track"})],
        gain + b"LYRICSBEGINla la laLYRICSEND" + old: [("an APE tag", set())],
    }.items():
        flags_right = head + SOUND + end
        if end.startswith(gain[32:]):  # say so in the footer
            at = len(head + SOUND) + len(gain) - 64 + 20
            flags_right = flags_right[:at] + bytes(4) + flags_right[at + 4 :]
        found = inside(flags_right)
        assert [(name, set(fields)) for name, fields in found.others] == others
        result = written(flags_right, Edit("disc", "disc", "2"))
        assert result.endswith(flags_right[len(head) :])
        assert inside(result).outside == found.outside


# --- FLAC -----------------------------------------------------------------------------

BLOCKS = [
    (0, b"info" * 8 + b"xx"),
    (3, b"seek" * 9),
    (6, bytes(500)),
    (2, b"testdata"),
    (1, b"\0" * 9),
]


def test_only_the_changed_comment_is_new() -> None:
    entries = [
        b"TITLE=T",
        b"artist=One",
        b"COMMENT=c",
        b"Artist=Two",
        b"odd",
        b"COMMENT=d",
        b"X=\xff",
    ]

    def song(entries: list[bytes]) -> bytes:
        comments = (4, flac_comments(entries, vendor=b"by hand"))
        return flac([BLOCKS[0], comments, *BLOCKS[1:]]) + SOUND

    data = song(entries)
    new = [b"TITLE=T", b"artist=" + ARABIC.encode(), b"COMMENT=c", b"odd", b"COMMENT=d", b"X=\xff"]
    assert written(data, artist(ARABIC), container="flac") == song(new)
    gone = [entry for entry in new if not entry.startswith(b"artist")]
    assert written(data, artist(None), container="flac") == song(gone)
    many = written(data, Edit("album_artist", "album_artist", "Many"), container="flac")
    assert many == song([*entries, b"ALBUMARTIST=Many"])


def test_a_flac_file_without_comments_gets_them() -> None:
    result = written(flac(BLOCKS) + SOUND, artist("A"), container="flac")
    assert result == flac([BLOCKS[0], (4, flac_comments([b"ARTIST=A"])), *BLOCKS[1:]]) + SOUND
    result = written(flac(BLOCKS[:1]) + SOUND, artist("A"), container="flac")
    assert result == flac([BLOCKS[0], (4, flac_comments([b"ARTIST=A"]))]) + SOUND


def test_flac_files_that_are_not_understood_are_refused() -> None:
    comments = (4, flac_comments([b"A=b"]))
    good = flac([BLOCKS[0], comments]) + SOUND
    cases = [
        id3([TITLE]) + good,
        good + id3v1(b"T", b"A"),
        flac([BLOCKS[0], comments, comments]) + SOUND,
        flac([comments, BLOCKS[0]]) + SOUND,
        flac([BLOCKS[0], (4, comments[1] + b"behind")]) + SOUND,
        flac([BLOCKS[0], (4, comments[1][:-1])]) + SOUND,
        good[:30],
        b"nothing at all",
    ]
    for data in cases:
        with pytest.raises(Strange):
            inside(data, "flac")
    assert inside(good + ape({"Artist": "A"}), "flac").others == (
        ("an APE tag", frozenset({"artist"})),
    )


# --- a careful copy -------------------------------------------------------------------


def test_the_copy_is_made_in_pieces_and_can_be_stopped() -> None:
    class Stop(Exception):
        pass

    def stop_after(calls: int) -> Callable[[], None]:
        left = [calls]

        def check() -> None:
            left[0] -= 1
            if left[0] < 0:
                raise Stop

        return check

    class Counting(io.BytesIO):
        largest = 0

        def write(self, data: bytes) -> int:  # type: ignore[override]
            self.largest = max(self.largest, len(data))
            return super().write(data)

    data = id3([TITLE]) + SOUND * 8000  # 6 MB
    out = Counting()
    tagfile.rewrite(io.BytesIO(data), out, "mp3", [artist("A")])
    assert out.getvalue().endswith(SOUND * 8000) and out.largest <= 1024 * 1024
    out = Counting()
    with pytest.raises(Stop):
        tagfile.rewrite(io.BytesIO(data), out, "mp3", [artist("A")], stop_after(2))
    assert len(out.getvalue()) < len(data) / 2
    with pytest.raises(Stop):
        tagfile.look_inside(io.BytesIO(data), "mp3", stop_after(2))


# --- any tag at all -------------------------------------------------------------------

names = st.from_regex(r"[A-Z][A-Z0-9]{3}", fullmatch=True)
raw_frames = st.lists(
    st.tuples(names.filter(lambda name: name != "TXXX"), st.binary(max_size=300))
    | st.builds(
        lambda name, text: text_frame("TXXX", f"{name}\0{text}", 3),
        st.text(st.characters(exclude_characters="\0", codec="utf-8"), max_size=8),
        st.text(st.characters(codec="utf-8"), max_size=20),
    ),
    max_size=12,
)
new_text = st.text(
    st.characters(codec="utf-8", exclude_categories=["Cc"]), min_size=1, max_size=300
)


@given(raw_frames, st.sampled_from([3, 4]), st.integers(0, 200), new_text, st.binary(max_size=99))
def test_random_frames_survive(
    frames: list[tuple[str, bytes]], version: int, padding: int, text: str, sound: bytes
) -> None:
    data = id3(frames, version, padding=padding) + b"\xff" + sound + b"\xff"
    result = written(data, artist(text))
    before, after = inside(data), inside(result)
    assert after.outside == before.outside
    changed = tagfile.raw_names("mp3", "artist")

    def others(found: Inside) -> list[tuple[str, str]]:
        return [fact for fact in found.facts if fact[0].lower() not in changed]

    assert others(after) == others(before)
    assert len(after.facts) == len(others(before)) + 1
    kept = [frame for frame in frames if frame[0] != "TPE1"]
    if len(kept) == len(others(before)):
        assert (
            written(result, artist(None))
            == (id3(kept, version, padding=padding) if kept else b"") + b"\xff" + sound + b"\xff"
        )


@given(
    st.lists(st.binary(max_size=60), max_size=10),
    st.lists(st.tuples(st.sampled_from([1, 2, 3, 5, 6, 9]), st.binary(max_size=90)), max_size=5),
    new_text,
)
def test_random_comments_survive(
    entries: list[bytes], blocks: list[tuple[int, bytes]], text: str
) -> None:
    data = flac([BLOCKS[0], *blocks, (4, flac_comments(entries))]) + SOUND
    before, after = (
        inside(data, "flac"),
        inside(written(data, Edit("title", "title", text), container="flac"), "flac"),
    )
    assert after.outside == before.outside
    kept = [fact for fact in before.facts if fact[0] != "TITLE"]
    assert [fact for fact in after.facts if fact[0] != "TITLE"] == kept
    assert len(after.facts) == len(kept) + 1


@given(st.sampled_from(["mp3", "flac"]), st.data())
def test_damaged_tags_are_refused_or_survive(container: str, data: st.DataObject) -> None:
    good = {
        "mp3": id3([TITLE, *KEPT], 3, padding=9) + SOUND[:40] + ape({"Artist": "A"}),
        "flac": flac([*BLOCKS, (4, flac_comments([b"A=b", b"ARTIST=c"]))]) + SOUND[:40],
    }[container]
    song = bytearray(good)
    for _ in range(data.draw(st.integers(1, 4))):
        song[data.draw(st.integers(0, len(song) - 1))] = data.draw(st.integers(0, 255))
    damaged = bytes(song[: data.draw(st.integers(1, len(song)))])
    try:
        before = inside(damaged, container)
    except Strange:
        return
    try:
        after = inside(written(damaged, artist("New"), container=container), container)
    except Strange:
        return
    assert after.outside == before.outside


def test_sizes_are_written_so_that_they_never_look_like_sound() -> None:
    big = ("PRIV", bytes(200_000))
    data = written(id3([big, TITLE], 4) + SOUND, artist("A"))
    assert max(data[6:10]) < 128 and max(data[14:18]) < 128
    assert struct.unpack(">I", written(id3([big]) + SOUND, artist("A"))[14:18]) == (200_000,)
    assert len(inside(data).facts) == 3
