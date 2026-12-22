"""A copy with new tags is refused unless everything else in the file is still there.

Some of these files hold what a program is known to drop or rewrite; for the others the writer
is broken on purpose, ffmpeg as well as MediaSift's own. The file must then stay as it was.
"""

from __future__ import annotations

import itertools
import struct
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mediasift.actions import retag, tagfile
from mediasift.actions.retag import TagEdit
from mediasift.actions.tagfile import Strange
from mediasift.core import ffmpeg
from mediasift.db.oplog import OpState
from mediasift.organize.music import propose_tag_edits
from tests.actions.retag_kit import (
    ARABIC,
    NAMES,
    SongWorld,
    ape,
    everything_but,
    flac,
    flac_blocks,
    flac_comments,
    id3,
    id3v1,
    lyrics3,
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


# --- a careless writer ----------------------------------------------------------------


def careless(monkeypatch: pytest.MonkeyPatch, change: Callable[..., None]) -> None:
    """``change(real, path, output, before, edits, cancel)`` writes the copy."""
    real = retag._write_copy
    monkeypatch.setattr(retag, "_write_copy", lambda *args: change(real, *args))


def song_like(world: SongWorld, name: str) -> bytes:
    return (world.songs / name.replace("book.m4b", "song.m4a")).read_bytes()


@pytest.mark.parametrize("name", ["song.m4a", "song.ogg", "song.opus"])
def test_a_tag_dropped_by_ffmpeg_refuses(
    world: SongWorld, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = ffmpeg.write_tagged_copy

    def drop(p: Path, o: Path, c: str, tags: dict[str, Any], *rest: Any, **more: Any) -> None:
        real(p, o, c, {**tags, "composer": None}, *rest, **more)

    monkeypatch.setattr(ffmpeg, "write_tagged_copy", drop)
    refused(world, name, song_like(world, name), "tags_lost")


@pytest.mark.parametrize("name", NAMES)
def test_other_sound_refuses(world: SongWorld, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def swap(real: Callable[..., None], path: Path, *rest: Any) -> None:
        source = "other.m4a" if path.suffix == ".m4b" else f"other{path.suffix}"
        real(world.songs / source, *rest)

    careless(monkeypatch, swap)
    refused(world, name, song_like(world, name), "sound_changed")


def broken_id3(monkeypatch: pytest.MonkeyPatch, change: Callable[[Any], None]) -> None:
    """``change`` spoils the tag the writer has read, before the edits."""
    real = tagfile._parse_id3

    def parse(source: Any) -> Any:
        tag = real(source)
        change(tag)
        return tag

    monkeypatch.setattr(tagfile, "_parse_id3", parse)


def test_a_broken_mp3_writer_is_found_out(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    song = (world.songs / "song.mp3").read_bytes()

    def drop(name: str) -> Callable[[Any], None]:
        def change(tag: Any) -> None:
            [frame] = [frame for frame in tag.frames if frame.name == name]
            tag.frames.remove(frame)

        return change

    def swap_two(tag: Any) -> None:
        tag.frames[-1], tag.frames[-2] = tag.frames[-2], tag.frames[-1]

    def twice(tag: Any) -> None:
        tag.frames.append(tag.frames[0])

    def shift(by: int) -> Callable[[Any], None]:
        def change(tag: Any) -> None:
            tag.size += by

        return change

    def version(tag: Any) -> None:
        tag.version = 7 - tag.version

    for number, (change, code) in enumerate(
        [
            (drop("TCOM"), "tags_lost"),
            (drop("TXXX:MYKEY"), "tags_lost"),
            (drop("APIC"), "cover_changed"),
            (swap_two, "tags_lost"),
            (twice, "tags_lost"),
            (shift(1), "sound_changed"),
            (shift(-1), "sound_changed"),
        ]
    ):
        with monkeypatch.context() as patched:
            broken_id3(patched, change)
            refused(world, f"{number}.mp3", song, code)
    with monkeypatch.context() as patched:
        broken_id3(patched, version)
        refused(
            world, "version.mp3", id3(FRAMES[:2]) + sound_of(world.songs / "song.mp3"), "tags_lost"
        )
    for number, size in enumerate(
        [
            lambda size: struct.pack(">I", size),
            lambda size: tagfile_syncsafe(size + 1),
            lambda size: tagfile_syncsafe(size - 1),
        ],
        20,
    ):
        with monkeypatch.context() as patched:
            patched.setattr(tagfile, "_to_syncsafe", size)
            refused(world, f"{number}.mp3", song, "not_faithful")


tagfile_syncsafe = tagfile._to_syncsafe


def test_a_writer_that_loses_what_is_not_sound_is_found_out(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tag at the end and the numbers for gapless playback: ffmpeg sees neither."""
    end = ape({"MP3GAIN_MINMAX": "100,200"})
    song = (world.songs / "song.mp3").read_bytes() + end
    real = tagfile._mp3_pieces

    def without_end(*args: Any) -> list[Any]:
        head, kept, last = real(*args)
        return [head, range(kept.start, kept.stop - len(end)), last]

    def without_gapless(*args: Any) -> list[Any]:
        head, kept, last = real(*args)
        at = song.index(b"Info", kept.start) + 141  # 120 of header, 21 of the encoder
        return [head, range(kept.start, at), bytes(3), range(at + 3, kept.stop), last]

    for name, broken in {"a.mp3": without_end, "b.mp3": without_gapless}.items():
        with monkeypatch.context() as patched:
            patched.setattr(tagfile, "_mp3_pieces", broken)
            refused(world, name, song, "sound_changed")


def test_a_broken_flac_writer_is_found_out(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    song = (world.songs / "song.flac").read_bytes()
    real_entries, real_pieces = tagfile._edited_entries, tagfile._flac_pieces

    def lose_the_last(entries: list[bytes], edit: Any) -> list[bytes]:
        return real_entries(entries[:-1], edit)

    def pieces(change: Callable[[list[Any]], None]) -> Callable[..., list[Any]]:
        def changed(*args: Any) -> list[Any]:
            found = real_pieces(*args)
            change(found)
            return found

        return changed

    def shift(found: list[Any]) -> None:
        found[-1] = range(found[-1].start + 1, found[-1].stop)

    def lose_the_padding(found: list[Any]) -> None:
        found[-3:-1] = []
        found[-3] = bytes([found[-3][0] | 128]) + found[-3][1:]

    for number, (name, broken, codes) in enumerate(
        [
            ("_edited_entries", lose_the_last, {"tags_lost"}),
            ("_flac_pieces", pieces(shift), {"sound_changed", "not_faithful"}),
            ("_flac_pieces", pieces(lose_the_padding), {"tags_lost", "cover_changed"}),
        ]
    ):
        with monkeypatch.context() as patched:
            patched.setattr(tagfile, name, broken)
            path = world.put(f"{number}.flac", song)
            world.scan()
            assert world.fix(path.name, artist="New").code in codes
            assert path.read_bytes() == song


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
            lambda real, p, o, before, edits, *rest: real(
                p, o, before, [replace(edits[0], text="X")], *rest
            ),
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
        chapters = ffmpeg.probe(path).chapters
        assert [chapter.title for chapter in chapters] == ["One", "الثاني"]
        world.scan()
        assert world.fix(name, artist="New").state is OpState.DONE
        assert ffmpeg.probe(path).chapters == chapters
        world.undo()
        with monkeypatch.context() as patched:
            careless(patched, lambda real, p, *rest, song=source: real(song, *rest))
            codes = ("chapters_changed", "cover_changed", "sound_changed")
            assert world.fix(name, artist="New").code in codes


# --- ID3 ------------------------------------------------------------------------------

UTF16 = ARABIC.encode("utf-16")
FRAMES = [
    text_frame("TIT2", "Title", 0),
    text_frame("TPE1", "Someone"),
    text_frame("TCON", "(17)", 0),
    text_frame("TSSE", "LAME 64bits version 3.100", 0),
    text_frame("TXXX", "MYKEY\0some value", 0),
    ("COMM", b"\0eng\0a real comment"),
    ("COMM", b"\1ara\xff\xfe\0\0" + UTF16),
    ("COMM", b"\0engiTunNORM\0 0000 0001"),
    ("USLT", b"\1ara\xff\xfe\0\0" + UTF16),
    ("POPM", b"me@example.org\0\xc4\0\0\0\1"),
    ("PRIV", b"WM/MediaClassPrimaryID\0" + bytes(range(16))),
    ("GEOB", b"\0application/x\0name\0what\0" + bytes(300)),
    ("UFID", b"http://musicbrainz.org\0abc"),
    ("WOAR", b"http://example.org/artist"),
    ("PCNT", b"\0\0\0\7"),
]


@pytest.mark.parametrize("version", [3, 4])
def test_everything_else_in_a_real_tag_is_kept(world: SongWorld, version: int) -> None:
    """Most old files have a comment, and every program leaves frames of its own."""
    sound = sound_of(world.songs / "plain-song.mp3")
    data = id3(FRAMES, version, padding=500) + sound
    path = world.put("a.mp3", data)
    before = ffmpeg.probe(path).container_tags
    assert any(name.startswith("comment") for name in before)  # "comment-eng" from ffmpeg 9 on
    assert before["genre"] == "Rock"
    tagged = fixed(world, "a.mp3", data, artist=ARABIC, date="1967")
    new = text_frame("TPE1", ARABIC, 1 if version == 3 else 3)
    year = text_frame("TYER", "1967", 0) if version == 3 else text_frame("TDRC", "1967", 3)
    assert tagged == id3([FRAMES[0], new, *FRAMES[2:], year], version, padding=500) + sound
    look = world.folder / "look.mp3"
    look.write_bytes(tagged)
    after = ffmpeg.probe(look).container_tags
    assert after == {**before, "artist": ARABIC, "date": "1967"}


def test_old_arabic_text_is_repaired(world: SongWorld) -> None:
    """What the feature is for: text of a cp1256 program, a comment and an old tag."""
    names = {"title": "نسم علينا الهوى", "artist": "فيروز", "album": "أندلسيات"}
    garbled = {name: text.encode("cp1256") for name, text in names.items()}
    frames = [
        ("TIT2", b"\0" + garbled["title"]),
        ("TPE1", b"\0" + garbled["artist"]),
        ("TALB", b"\0" + garbled["album"]),
        ("COMM", b"\0ara\0" + "تحميل".encode("cp1256")),
    ]
    sound = sound_of(world.songs / "plain-song.mp3")
    old = id3v1(garbled["title"], garbled["artist"], comment=b"www.example.org")
    path = world.put("a.mp3", id3(frames) + sound + old)
    world.scan()
    world.read_all_metadata()
    [proposal] = propose_tag_edits(world.db)
    assert proposal.changes == names
    [result] = world.retag(TagEdit(proposal.file.id, proposal.changes)).results
    assert result.state is OpState.DONE, result.message
    assert {name: world.tags("a.mp3")[name] for name in names} == names
    tagged = path.read_bytes()
    assert tagged.endswith(sound + id3v1(b"", b"", comment=b"www.example.org"))
    assert frames[3][1] in tagged
    world.undo()
    assert path.read_bytes() == id3(frames) + sound + old


def test_a_file_without_any_tag_gets_one(world: SongWorld) -> None:
    sound = sound_of(world.songs / "plain-song.mp3")
    tagged = fixed(world, "a.mp3", sound, artist=ARABIC, date="2011-02-03")
    assert tagged[:4] == b"ID3\x03" and tagged.endswith(sound)


def test_a_file_with_only_the_old_tag(world: SongWorld) -> None:
    """Its text must not vanish behind the new tag. ffprobe cannot show the garbled title."""
    sound = sound_of(world.songs / "plain-song.mp3")
    title = "نسم".encode("cp1256")
    old = id3v1(title, b"Someone ", year=b"1999", genre=100, track=4, comment=b"hello")
    path = world.put("a.mp3", sound + old)
    world.scan()
    result = world.fix("a.mp3", artist=ARABIC)
    assert result.state is OpState.DONE, result.message
    found = ffmpeg.probe(path).container_tags
    assert found["title"] == title.decode("latin-1") and found["artist"] == ARABIC
    assert (found["date"], found["track"], found["comment"]) == ("1999", "4", "hello")
    assert found["genre"] == "Humour"
    assert path.read_bytes().endswith(sound + old[:33] + bytes(30) + old[63:])
    world.undo()
    assert path.read_bytes() == sound + old


def test_another_tag_at_the_end(world: SongWorld) -> None:
    """Kept as it is, unless it says the field that changes: some players would show that."""
    front = id3(FRAMES) + sound_of(world.songs / "plain-song.mp3")
    gain = ape({"MP3GAIN_MINMAX": "100,200", "Title": "Title"}) + id3v1(b"Title", b"")
    assert fixed(world, "a.mp3", front + gain).endswith(gain[:-95] + b"New" + gain[-92:])
    says = "an APE tag with its own artist"
    refused(world, "b.mp3", front + ape({"Artist": "Someone"}), "unsupported", says)
    refused(world, "c.mp3", front + lyrics3({"EAR": "Someone"}), "unsupported", "Lyrics3")
    refused(world, "d.mp3", id3([], 2) + front, "unsupported")


def test_the_first_frame_with_the_length_is_kept(world: SongWorld) -> None:
    """Also the kind (VBRI) that ffmpeg does not write."""
    sound = bytearray(sound_of(world.songs / "plain-song.mp3"))
    at = sound.index(b"Info")
    assert at < 40
    sound[4:200] = bytes(196)
    facts = bytes(4) + len(sound).to_bytes(4, "big") + bytes([0, 0, 0, 78, 0, 0, 0, 0])
    sound[36:58] = b"VBRI\0\1" + facts
    assert fixed(world, "a.mp3", id3(FRAMES) + bytes(sound)).endswith(bytes(sound))


# --- other formats --------------------------------------------------------------------


def test_everything_else_in_a_flac_file_is_kept(world: SongWorld) -> None:
    song = (world.songs / "song.flac").read_bytes()
    blocks, sound = flac_blocks(song)
    entries = [b"ARTIST=One", b"ARTIST=Two", b"TITLE=T", b"COMMENT=mine", b"Comment=more"]
    entries += [b"DESCRIPTION=d", b"ENCODER=by hand"]
    seek = (3, bytes(8) + bytes(8) + b"\x10\0")

    def made(entries: list[bytes]) -> bytes:
        comments = (4, flac_comments(entries, vendor=b"reference libFLAC 1.3.2"))
        others = [block for block in blocks[1:] if block[0] != 4]
        return flac([blocks[0], seek, comments, (2, b"testprogram"), *others]) + sound

    assert any(kind == 6 for kind, _data in blocks)  # with its cover
    title = fixed(world, "a.flac", made(entries), title=ARABIC)
    assert title == made([*entries[:2], b"TITLE=" + ARABIC.encode(), *entries[3:]])
    artist = fixed(world, "b.flac", made(entries), artist="New")
    assert artist == made([b"ARTIST=New", *entries[2:]])


def test_flac_files_with_a_foreign_tag_are_refused(world: SongWorld) -> None:
    song = (world.songs / "song.flac").read_bytes()
    refused(world, "a.flac", id3(FRAMES) + song, "unsupported", "in front")
    refused(world, "b.flac", song + id3v1(b"T", b"A"), "unsupported")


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


@pytest.mark.parametrize("container", ["mp4", "ogg"])
@settings(
    max_examples=60,
    deadline=None,
)
@given(data=st.data())
def test_damaged_files_are_refused_not_crashed_on(
    songs: Path, container: str, data: st.DataObject
) -> None:
    name = {"mp4": "song.m4a", "ogg": "song.ogg"}[container]
    song = bytearray((songs / name).read_bytes())
    for _ in range(data.draw(st.integers(1, 5))):
        song[data.draw(st.integers(0, min(len(song) - 1, 3000)))] = data.draw(st.integers(0, 255))
    with suppress(Strange):
        tagfile.look_inside(BytesIO(song[: data.draw(st.integers(1, len(song)))]), container)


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
