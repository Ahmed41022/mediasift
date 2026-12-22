"""A copy with new tags is refused unless everything else in the file is still there.

Half of these files hold something ffmpeg is known to drop or rewrite; the others make ffmpeg
(replaced by a careless one) damage the copy. In every case the file must stay as it was.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mediasift.actions import retag
from mediasift.core import ffmpeg
from mediasift.core.errors import SafetyError
from mediasift.db.oplog import OpState
from tests.actions.retag_kit import (
    ARABIC,
    NAMES,
    SongWorld,
    everything_but,
    id3,
    id3v1,
    sound_of,
    text_frame,
)
from tests.media.ffmpeg_util import requires_ffmpeg, run_ffmpeg_with_tags

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@pytest.fixture
def world(tmp_path: Path, songs: Path) -> Iterator[SongWorld]:
    made = SongWorld(tmp_path, songs)
    yield made
    made.close()


def refused(world: SongWorld, rel: str, data: bytes, code: str, says: str = "") -> None:
    path, stored = world.put(rel, data), world.quarantined()
    world.scan()
    result = world.fix(rel, artist="New")
    assert (result.state, result.code) == (OpState.SKIPPED, code), result.message
    assert says in result.message
    assert path.read_bytes() == data and world.quarantined() == stored
    world.nothing_left_over()


def fixed(world: SongWorld, rel: str, data: bytes, **changes: str | None) -> bytes:
    """The edit is done; undo brings the bytes back. Returns the bytes with the new tags."""
    path = world.put(rel, data)
    world.scan()
    result = world.fix(rel, **(changes or {"artist": "New"}))
    assert result.state is OpState.DONE, result.message
    tagged = path.read_bytes()
    world.undo()
    assert path.read_bytes() == data
    return tagged


# --- a careless ffmpeg ----------------------------------------------------------------


def careless(monkeypatch: pytest.MonkeyPatch, change: Callable[..., None]) -> None:
    """``change(real, path, output, container, tags, options)`` takes the place of ffmpeg."""
    real = ffmpeg.write_tagged_copy

    def hooked(*args: Any, **kwargs: Any) -> None:
        change(lambda *a: real(*a, **kwargs), *args)

    monkeypatch.setattr(ffmpeg, "write_tagged_copy", hooked)


@pytest.mark.parametrize("name", NAMES)
def test_a_dropped_tag_refuses(
    world: SongWorld, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def drop(real: Callable[..., None], p: Path, o: Path, c: str, tags: Any, *rest: Any) -> None:
        real(p, o, c, {**tags, "composer": None}, *rest)

    careless(monkeypatch, drop)
    refused(
        world, name, (world.songs / name.replace("book.m4b", "song.m4a")).read_bytes(), "tags_lost"
    )


@pytest.mark.parametrize("name", NAMES)
def test_other_sound_refuses(world: SongWorld, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def swap(real: Callable[..., None], path: Path, *rest: Any) -> None:
        source = "other.m4a" if path.suffix == ".m4b" else f"other{path.suffix}"
        real(world.songs / source, *rest)

    careless(monkeypatch, swap)
    refused(
        world,
        name,
        (world.songs / name.replace("book.m4b", "song.m4a")).read_bytes(),
        "sound_changed",
    )


def test_a_lost_cover_a_missing_edit_and_garbage_refuse(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    song = (world.songs / "song.mp3").read_bytes()
    with monkeypatch.context() as patched:
        careless(patched, lambda real, p, *rest: real(world.songs / "tagged-song.mp3", *rest))
        refused(world, "a.mp3", song, "cover_changed")
    with monkeypatch.context() as patched:
        careless(
            patched,
            lambda real, p, o, c, tags, *rest: real(p, o, c, {**tags, "artist": "X"}, *rest),
        )
        refused(world, "b.mp3", song, "not_written")
    with monkeypatch.context() as patched:
        careless(patched, lambda real, p, o, *rest: o.write_bytes(b"\0" * 9000))
        refused(world, "c.mp3", song, "not_faithful")
    with monkeypatch.context() as patched:
        careless(patched, lambda real, p, o, *rest: None)
        refused(world, "d.mp3", song, "not_faithful")


def test_a_shorter_copy_refuses(world: SongWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    def cut(real: Callable[..., None], path: Path, output: Path, *rest: Any) -> None:
        real(path, output, *rest)
        data = output.read_bytes()
        output.write_bytes(data[: len(data) * 3 // 4])

    careless(monkeypatch, cut)
    refused(world, "a.mp3", (world.songs / "song.mp3").read_bytes(), "sound_changed")


def test_chapters_are_kept_or_the_edit_is_refused(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marks = tmp_path / "marks.txt"
    marks.write_text(
        ";FFMETADATA1\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=900\ntitle=One\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=900\nEND=2000\ntitle=الثاني\n",
        encoding="utf-8",
    )
    for name in ("book.m4b", "book.mp3"):
        source = world.songs / f"song{'.m4a' if name.endswith('b') else '.mp3'}"
        book = tmp_path / f"made-{name}"
        args = ["-i", str(source), "-i", str(marks), "-map", "0:a", "-map_metadata", "0"]
        args += ["-map_chapters", "1", "-c", "copy"]
        args += ["-f", "ipod"] if name.endswith("b") else []
        run_ffmpeg_with_tags(args, book, {})
        path = world.put(name, book.read_bytes())
        chapters = ffmpeg.chapters(path)
        assert [chapter.title for chapter in chapters] == ["One", "الثاني"]
        world.scan()
        assert world.fix(name, artist="New").state is OpState.DONE
        assert ffmpeg.chapters(path) == chapters
        world.undo()
        with monkeypatch.context() as patched:
            careless(patched, lambda real, p, *rest, song=source: real(song, *rest))
            assert world.fix(name, artist="New").code in ("chapters_changed", "cover_changed")


# --- ID3 ------------------------------------------------------------------------------

BASE = [text_frame("TIT2", "Title"), text_frame("TPE1", "Someone"), text_frame("TCON", "(17)")]


@pytest.mark.parametrize("version", [3, 4])
def test_the_id3_version_is_kept(world: SongWorld, version: int) -> None:
    sound = sound_of(world.songs / "plain-song.mp3")
    frames = [
        text_frame("TIT2", ARABIC, 1),
        text_frame("TYER" if version == 3 else "TDRC", "1967"),
        text_frame("TSSE", "LAME 64bits version 3.100", 0),
        text_frame("TSRC", "USRC17607839", 0),
        text_frame("TXXX", "MYKEY\0some value", 3 if version == 4 else 0),
    ]
    tagged = fixed(world, "a.mp3", id3(frames, version, padding=500) + sound, artist=ARABIC)
    assert tagged[:4] == b"ID3" + bytes([version])
    path = world.folder / "look.mp3"
    path.write_bytes(tagged)
    facts = retag._look_inside(path, "mp3").facts
    assert facts[("TPE1", ARABIC)] == facts[("TIT2", ARABIC)] == 1
    assert facts[("TSSE", "LAME 64bits version 3.100")] == 1
    assert facts[("TXXX:MYKEY", "some value")] == 1


def test_a_file_without_any_tag_gets_one(world: SongWorld) -> None:
    sound = sound_of(world.songs / "plain-song.mp3")
    tagged = fixed(world, "a.mp3", sound, artist=ARABIC, date="2011-02-03")
    assert tagged[:4] == b"ID3\x03" and sound[2000:] in tagged


def test_a_genre_kept_as_a_number_stays_the_same_genre(world: SongWorld) -> None:
    fixed(world, "a.mp3", id3(BASE) + sound_of(world.songs / "plain-song.mp3"))


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("COMM", b"\0eng\0a real comment"),
        ("USLT", b"\0eng\0the words"),
        ("POPM", b"me@example.org\0\xc4\0\0\0\1"),
        ("UFID", b"http://musicbrainz.org\0abc"),
        ("WOAR", b"http://example.org/artist"),
        ("RVA2", b"track\0\1\0\0\0"),
    ],
)
def test_a_frame_ffmpeg_would_lose_refuses(world: SongWorld, name: str, payload: bytes) -> None:
    """Or keeps: then it must be there. Never may it be missing without a word."""
    data = id3([*BASE, (name, payload)]) + sound_of(world.songs / "plain-song.mp3")
    path = world.put("a.mp3", data)
    world.scan()
    result = world.fix("a.mp3", artist="New")
    if result.state is OpState.DONE:
        assert payload in path.read_bytes()
    else:
        assert result.code == "tags_lost" and name in result.message
        assert path.read_bytes() == data


def test_id3_tags_that_are_not_understood_refuse(world: SongWorld) -> None:
    sound = sound_of(world.songs / "plain-song.mp3")
    good = id3(BASE)
    title = b"TIT2" + bytes([0, 0, 0, 5, 0, 0]) + b"\0abcd"
    head = b"ID3\x03\0\0\0\0\0"
    cases = {
        "v2.2": id3([], 2) + sound,
        "two": good + good + sound,
        "flags": good[:5] + b"\x40" + good[6:] + sound,
        "frame flags": head + bytes([len(title)]) + title[:9] + b"\x80" + title[10:] + sound,
        "garbage": head + bytes([len(title) + 20]) + title + b"garbage in the paddi" + sound,
        "behind": head + bytes([len(title) + 20]) + title + bytes(12) + b"behind!!" + sound,
        "ape": good + sound + b"APETAGEX" + bytes(24),
        "lyrics": good + sound + b"LYRICSBEGIN" + b"000011LYRICS200",
    }
    for name, data in cases.items():
        refused(world, f"{name}.mp3", data, "unsupported")


def test_an_old_tag_at_the_end(world: SongWorld) -> None:
    """Rewritten when it can hold the text, left out when not, and never lost with news in it."""
    data = id3(BASE) + sound_of(world.songs / "plain-song.mp3")
    plain = fixed(world, "a.mp3", data + id3v1(b"Title", b"Someone", genre=17))
    assert plain[-128:].startswith(b"TAG") and plain[-95:-92] == b"New"
    arabic = fixed(world, "b.mp3", data + id3v1(b"Title", b"Someone"), artist=ARABIC)
    assert arabic[-128:-125] != b"TAG"
    news = data + id3v1(b"Another title", b"Someone")
    refused(world, "c.mp3", news, "unsupported", "ID3v1")
    refused(world, "d.mp3", data + id3v1(b"Title", b"Someone", year=b"1999"), "unsupported")


def test_the_other_kind_of_length_header(world: SongWorld) -> None:
    """Of the first encoder for variable bit rates: the first frame says VBRI, not Xing."""
    sound = bytearray(sound_of(world.songs / "plain-song.mp3"))
    at = sound.index(b"Info")
    assert at < 40
    sound[4:200] = bytes(196)
    sound[36:58] = (
        b"VBRI\0\1" + bytes(4) + len(sound).to_bytes(4, "big") + bytes([0, 0, 0, 78, 0, 0, 0, 0])
    )
    tagged = fixed(world, "a.mp3", id3(BASE) + bytes(sound))
    assert b"VBRI" not in tagged and (b"Info" in tagged or b"Xing" in tagged)


# --- other formats --------------------------------------------------------------------


def flac_with(world: SongWorld, kind: int, block: bytes) -> bytes:
    """The song with one more block, right after the first."""
    data = (world.songs / "song.flac").read_bytes()
    first = 4 + 4 + int.from_bytes(data[5:8], "big")
    return data[:first] + bytes([kind]) + len(block).to_bytes(3, "big") + block + data[first:]


def test_flac_blocks(world: SongWorld) -> None:
    refused(world, "a.flac", flac_with(world, 2, b"test" + b"program data"), "tags_lost", "block")
    fixed(world, "b.flac", flac_with(world, 1, bytes(300)))  # padding holds nothing
    song = (world.songs / "song.flac").read_bytes()
    refused(world, "c.flac", song + id3v1(b"T", b"A"), "unsupported")
    refused(world, "d.flac", id3(BASE) + song, "unsupported")


def test_a_repeated_tag_is_not_lost(world: SongWorld) -> None:
    """Two artists in two comments: ffmpeg joins them, so an edit of the title must refuse."""
    song = (world.songs / "plain-song.flac").read_bytes()
    comments = [b"ARTIST=One", b"ARTIST=Two", b"TITLE=T"]
    block = bytes(4) + len(comments).to_bytes(4, "little")
    block += b"".join(len(c).to_bytes(4, "little") + c for c in comments)
    out, at, last = song[:4], 4, False
    while not last:
        last, kind = bool(song[at] & 128), song[at] & 127
        size = int.from_bytes(song[at + 1 : at + 4], "big")
        body = block if kind == 4 else song[at + 4 : at + 4 + size]
        out += bytes([song[at]]) + len(body).to_bytes(3, "big") + body
        at += 4 + size
    data = out + song[at:]
    path = world.put("a.flac", data)
    world.scan()
    result = world.fix("a.flac", title="New")
    assert result.code == "tags_lost" and "ARTIST" in result.message
    assert path.read_bytes() == data


def test_an_ogg_file_with_a_cover_or_two_streams_is_refused(
    world: SongWorld, tmp_path: Path
) -> None:
    song = (world.songs / "song.ogg").read_bytes()
    refused(world, "a.ogg", song + song, "unsupported")
    picture = "AAAAAwAAAAlpbWFnZS9wbmcAAAAA" + "AAAAIAAAACAAAAAYAAAAAAAAAAA="
    covered = tmp_path / "covered.ogg"
    args = ["-i", str(world.songs / "song.ogg"), "-c", "copy"]
    args += ["-metadata:s:a:0", f"METADATA_BLOCK_PICTURE={picture}"]
    run_ffmpeg_with_tags(args, covered, {})
    path = world.put("b.ogg", covered.read_bytes())
    world.scan()
    assert world.fix("b.ogg", artist="New").state is OpState.SKIPPED
    assert path.read_bytes() == covered.read_bytes()


def atom(name: bytes, body: bytes) -> bytes:
    return (len(body) + 8).to_bytes(4, "big") + name + body


def test_an_itunes_item_ffmpeg_does_not_know_is_refused(world: SongWorld) -> None:
    """ "moov" is at the end of these files, so an item can be added without moving sound."""
    data = (world.songs / "song.m4a").read_bytes()
    item = atom(
        b"----",
        atom(b"mean", bytes(4) + b"com.apple.iTunes")
        + atom(b"name", bytes(4) + b"iTunNORM")
        + atom(b"data", bytes([0, 0, 0, 1, 0, 0, 0, 0]) + b" 0000"),
    )
    end = data.index(b"ilst") - 4 + int.from_bytes(data[data.index(b"ilst") - 4 :][:4], "big")
    grown = bytearray(data[:end] + item + data[end:])
    for name in (b"moov", b"udta", b"meta", b"ilst"):
        at = data.index(name) - 4
        size = int.from_bytes(data[at : at + 4], "big") + len(item)
        grown[at : at + 4] = size.to_bytes(4, "big")
    assert data.index(b"mdat") < data.index(b"moov")
    refused(world, "a.m4a", bytes(grown), "tags_lost", "iTunNORM")


def test_the_time_of_a_recording_is_kept(world: SongWorld, tmp_path: Path) -> None:
    """The reader dates a voice memo by it, and ffmpeg leaves it out unless told not to."""
    stamp = "2024-06-01T12:34:56.000000Z"
    memo = tmp_path / "memo.m4a"
    args = ["-i", str(world.songs / "plain-song.m4a"), "-c", "copy"]
    run_ffmpeg_with_tags(args, memo, {"creation_time": stamp, "title": "Memo"})
    path = world.put("memo.m4a", memo.read_bytes())
    world.scan()
    assert world.fix("memo.m4a", title="Another").state is OpState.DONE
    assert ffmpeg.probe(path).container_tags["creation_time"] == stamp


def test_the_brand_of_an_audio_book_is_kept(world: SongWorld) -> None:
    data = bytearray((world.songs / "song.m4a").read_bytes())
    data[8:12] = b"M4B "
    assert fixed(world, "a.m4b", bytes(data))[4:12] == b"ftypM4B "


@pytest.mark.parametrize("container", ["mp3", "flac", "mp4", "ogg"])
@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(data=st.data())
def test_damaged_files_are_refused_not_crashed_on(
    tmp_path: Path, songs: Path, container: str, data: st.DataObject
) -> None:
    ext = {"mp4": "m4a"}.get(container, container)
    song = bytearray((songs / f"song.{ext}").read_bytes())
    for _ in range(data.draw(st.integers(1, 5))):
        song[data.draw(st.integers(0, min(len(song) - 1, 3000)))] = data.draw(st.integers(0, 255))
    path = tmp_path / f"damaged.{ext}"
    path.write_bytes(song[: data.draw(st.integers(1, len(song)))])
    try:
        retag._look_inside(path, container)
    except SafetyError as exc:
        assert exc.code == "unsupported"


# --- undo is the identity for any edits -----------------------------------------------

_COUNTER = itertools.count()
texts = st.none() | st.text(
    st.sampled_from("aB1 ;=\\/#'\"%-_&éأبجد\u0301😀"), min_size=1, max_size=12
).filter(lambda text: text == text.strip())
edits = st.dictionaries(st.sampled_from(retag.FIELDS), texts, min_size=1, max_size=4)


@settings(
    max_examples=8,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(plan=st.lists(st.tuples(st.sampled_from(NAMES), edits), min_size=1, max_size=4))
def test_random_edits_change_only_what_was_asked_and_undo_is_the_identity(
    tmp_path: Path, songs: Path, plan: list[tuple[str, dict[str, str | None]]]
) -> None:
    world = SongWorld(tmp_path / f"case{next(_COUNTER)}", songs)
    try:
        for name in {name for name, _changes in plan}:
            world.put(name)
        world.scan()
        before, rows = world.files(), world.rows()
        for name, changes in plan:
            old, data = world.tags(name), world.path(name).read_bytes()
            result = world.fix(name, **changes)
            if result.state is OpState.DONE:
                new = {field: text for field, text in changes.items() if text is not None}
                assert world.tags(name) == everything_but(old, *changes) | new
            else:  # a text this format cannot hold, or no change
                assert result.code in ("not_written", "no_change", "tags_lost"), result
                assert world.path(name).read_bytes() == data
        while world.quarantined() and world.files() != before:
            assert world.undo().results
        assert world.files() == before
        assert {rel: row.id for rel, row in world.rows().items()} == {
            rel: row.id for rel, row in rows.items()
        }
        scan = world.scan()
        assert (scan.new, scan.missing, scan.changed) == (0, 0, 0)
        world.nothing_left_over()
    finally:
        world.close()
