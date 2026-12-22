"""Fixing tags: what changes, what stays, what is refused, and undo as the identity."""

from __future__ import annotations

import errno
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from mediasift.actions import fsops, retag, tagfile
from mediasift.actions.fsops import is_temp_name
from mediasift.actions.manifest import latest_events, read_manifest
from mediasift.actions.retag import TagEdit, plan_retag, retag_files
from mediasift.core import ffmpeg
from mediasift.core.errors import LibraryError, ReaderError, SafetyError
from mediasift.core.paths import QUARANTINE_FOLDER, fs_path
from mediasift.core.types import FileStatus
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionKind, SessionState
from mediasift.db.roots import RootsRepo
from mediasift.hashing.audio_fp import AUDIO_FP_VERSION, FEATURE_AFP
from mediasift.jobs.context import CancelToken, JobContext
from tests.actions.conftest import digest, set_read_only
from tests.actions.move_kit import everything_below
from tests.actions.retag_kit import (
    ARABIC,
    NAMES,
    SongWorld,
    everything_but,
    remember_answers,
    times,
)
from tests.actions.test_plan_world import MTIME
from tests.media.ffmpeg_util import requires_ffmpeg

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@pytest.fixture
def world(tmp_path: Path, songs: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SongWorld]:
    remember_answers(monkeypatch)
    made = SongWorld(tmp_path, songs)
    yield made
    made.close()


def hashes(path: Path) -> object:
    return ffmpeg.stream_hashes(path), ffmpeg.probe(path).chapters


# --- the good case --------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_only_the_asked_tags_change_and_undo_is_the_identity(world: SongWorld, name: str) -> None:
    path = world.put(name)
    world.scan()
    world.read_all_metadata()
    original, before, streams = path.read_bytes(), world.tags(name), hashes(path)
    row = world.record(name)

    result = world.fix(name, artist=ARABIC, title="New: a=b; c", album=None, album_artist="Many")

    assert (result.state, result.code, result.message) == (OpState.DONE, None, "")
    assert result.before == {
        "artist": "Old artist",
        "title": "Old title",
        "album": None if "album" not in before else "Old album",
        "album_artist": None,
    }
    changed = {"artist": ARABIC, "title": "New: a=b; c", "album_artist": "Many"}
    names = ("artist", "title", "album", "album_artist")
    assert world.tags(name) == everything_but(before, *names) | changed
    assert hashes(path) == streams  # sound, cover and chapters
    assert times(path) == MTIME and path.read_bytes() != original
    assert world.quarantined() == [original]
    world.nothing_left_over()

    # The row kept its id and describes the new file; the scan finds nothing to do.
    fixed = world.record(name)
    assert fixed.id == row.id and fixed.signature.inode != row.signature.inode
    assert world.full_hash(name) == digest(path.read_bytes())
    stored = world.metadata(name)
    assert stored is not None and (stored.artist, stored.album) == (ARABIC, None)
    scan = world.scan()
    assert (scan.new, scan.missing, scan.changed) == (0, 0, 0)

    undone = world.undo()
    assert undone.state is SessionState.DONE and [r.restored for r in undone.results] == [path]
    assert path.read_bytes() == original and times(path) == MTIME
    assert world.record(name) == row and world.full_hash(name) == digest(original)
    assert world.metadata(name) is not None
    assert world.tags(name) == before
    assert len(world.quarantined()) == 1 and world.quarantined() != [original]
    world.nothing_left_over()
    with pytest.raises(SafetyError, match="nothing to undo"):
        world.undo()


def test_every_field_can_be_changed_and_removed(world: SongWorld) -> None:
    new = {
        "artist": "A",
        "album": "B",
        "title": "C",
        "track": "7",
        "album_artist": "D",
        "disc": "2/2",
        "genre": "Weird genre",
        "date": "2011",
    }
    assert set(new) == set(retag.FIELDS)
    for name in NAMES:
        world.put(name)
    world.scan()
    report = world.retag(*(TagEdit(world.record(n).id, new) for n in NAMES))
    assert [(r.code, r.message) for r in report.results if r.state is not OpState.DONE] == []
    for name in NAMES:
        found = world.tags(name)
        assert {field: found.get(field) for field in new} == new, name
        assert found["composer"] == "Riyad"
    gone = dict.fromkeys(new)
    report = world.retag(*(TagEdit(world.record(n).id, gone) for n in NAMES))
    assert [(r.code, r.message) for r in report.results if r.state is not OpState.DONE] == []
    assert all(set(world.tags(name)) & set(new) == set() for name in NAMES)


def test_the_fingerprint_is_kept_and_other_features_are_not(world: SongWorld) -> None:
    """The new file has the old one's time and may have its size: only what is proven stays."""
    world.put("song.mp3")
    world.scan()
    record = world.record("song.mp3")
    state = (record.signature.size, record.signature.mtime_ns)
    repo = FeaturesRepo(world.db)
    repo.put_many(
        [
            FeatureValue(record.id, FEATURE_AFP, AUDIO_FP_VERSION, b"sound", *state),
            FeatureValue(record.id, "partial", 1, b"old content", *state),
        ]
    )
    assert world.fix("song.mp3", title="New title").state is OpState.DONE  # the same length
    assert repo.get(record.id, FEATURE_AFP, AUDIO_FP_VERSION) == b"sound"
    assert repo.get(record.id, "partial", 1) is None
    world.undo()
    assert repo.get(record.id, FEATURE_AFP, AUDIO_FP_VERSION) == b"sound"


ODD_NAMES = [
    "-map 0 it's 100% %d %%.mp3",
    "file:x.mp3" if sys.platform != "win32" else "file;x.mp3",
    "أغنية قديمة.flac",
    "a|b \"quoted\" 'x' \\.ogg" if sys.platform != "win32" else "a&b 'x' ^.ogg",
    "صور/-y.m4a",
]


@pytest.mark.parametrize("rel", ODD_NAMES)
def test_odd_names(world: SongWorld, rel: str) -> None:
    path = world.put(rel)
    world.scan()
    before = world.files()
    assert world.fix(rel, artist="-i", title="%s 'x' \"y\"").state is OpState.DONE
    assert world.tags(rel)["artist"] == "-i" and world.tags(rel)["title"] == "%s 'x' \"y\""
    assert [p for p in path.parent.iterdir() if p.name != QUARANTINE_FOLDER] == [path]
    world.undo()
    assert world.files() == before


def test_a_long_path(world: SongWorld) -> None:
    folder = world.root().path
    parts = ["أ" * 60, "b" * 90, "c" * 90, "d" * 90]
    deep = folder.joinpath(*parts)
    os.makedirs(fs_path(deep))
    path = deep / "song.mp3"
    assert len(str(path)) > 300
    data = (world.songs / "song.mp3").read_bytes()
    with open(fs_path(path), "wb") as file:
        file.write(data)
    world.scan()
    rel = str(path.relative_to(folder))
    assert world.fix(rel, artist=ARABIC).state is OpState.DONE
    assert world.tags(rel)["artist"] == ARABIC
    world.undo()
    with open(fs_path(path), "rb") as file:
        assert file.read() == data


def test_the_log_and_the_manifest_say_everything(world: SongWorld) -> None:
    path = world.put("a/song.mp3")
    world.scan()
    original = path.read_bytes()
    report = world.retag(world.edit("a/song.mp3", artist="X"))
    assert report.session_id is not None
    session = OpLogRepo(world.db).get_session(report.session_id)
    assert (session.kind, session.state) == (SessionKind.RETAG, SessionState.DONE)
    [op] = world.operations(report.session_id)
    assert (op.action, op.src, op.full_hash) == (OpAction.RETAG, path, digest(original))
    assert op.dst is not None and op.dst.read_bytes() == original
    assert op.detail["changes"] == {"artist": ["Old artist", "X"]}
    assert op.detail["planned"]["tagged_hash"] == digest(path.read_bytes()).hex()
    entries = read_manifest(Path(op.detail["manifest"]))
    assert [entry.event for entry in entries] == ["pending", "done"]
    assert entries[0].src == path and entries[0].dst == op.dst
    assert entries[0].extra == op.detail["planned"]
    world.undo()
    events = latest_events(read_manifest(Path(op.detail["manifest"])))
    assert events[op.id].event == "undone"


# --- dry run --------------------------------------------------------------------------


def test_a_dry_run_lists_the_edits_and_changes_nothing(world: SongWorld) -> None:
    world.put("song.mp3")
    world.put("song.flac")
    world.write("song.wav", b"not looked at")
    world.scan()
    world.read_all_metadata()
    before = everything_below(world.folder)
    sessions = world.count_rows("op_sessions")
    plan = plan_retag(
        world.db,
        [
            world.edit("song.mp3", artist=ARABIC, genre=None),
            world.edit("song.flac", artist="Old artist"),
            world.edit("song.wav", artist="A"),
            TagEdit(999, {"artist": "A"}),
        ],
    )
    [planned] = plan.edits
    assert planned.file == world.record("song.mp3")
    assert planned.changes == {"artist": ARABIC, "genre": None}
    assert planned.before == {"artist": "Old artist", "genre": "Rock"}
    codes = [(refused.code, refused.path) for refused in plan.refused]
    assert codes == [
        ("no_change", world.path("song.flac")),
        ("unsupported", world.path("song.wav")),
        ("unknown_file", None),
    ]
    assert everything_below(world.folder) == before
    assert world.count_rows("op_sessions") == sessions


def test_nothing_is_done_without_edits_or_in_a_library_opened_for_reading(
    world: SongWorld,
) -> None:
    world.put("song.mp3")
    world.scan()
    report = world.retag()
    assert (report.session_id, report.results) == (None, ())
    edit = world.edit("song.mp3", artist="A")
    before = everything_below(world.root().path)
    world.db.close()
    reader = Database.open(world.folder / "library", write=False)
    with reader, pytest.raises(LibraryError, match="reading only"):
        retag_files(reader, [edit])
    world.reopen()
    assert everything_below(world.root().path) == before


# --- refusals -------------------------------------------------------------------------


def refused(world: SongWorld, rel: str, code: str, **changes: str | None) -> None:
    """The edit is refused with ``code``; nothing in the folder changed, and it was logged."""
    before = everything_below(world.root().path)
    report = world.retag(world.edit(rel, **(changes or {"artist": "New"})))
    [result] = report.results
    assert (result.state, result.code) == (OpState.SKIPPED, code), result.message
    assert result.message
    assert report.session_id is not None and report.state is SessionState.FAILED
    [op] = world.operations(report.session_id)
    assert (op.state, op.detail["code"]) == (OpState.SKIPPED, code)
    # The quarantine may have got an empty session folder; files are as they were.
    assert [e for e in everything_below(world.root().path) if QUARANTINE_FOLDER not in e[0]] == [
        e for e in before if QUARANTINE_FOLDER not in e[0]
    ]
    assert world.quarantined() == []


def test_a_file_changed_since_the_scan_is_refused(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    path.write_bytes(path.read_bytes() + b"x")
    refused(world, "song.mp3", "changed")


def test_a_missing_file_is_refused(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    path.rename(world.folder / "elsewhere.mp3")
    refused(world, "song.mp3", "missing")


def test_a_read_only_file_is_refused(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    set_read_only(path)
    try:
        refused(world, "song.mp3", "file_read_only")
    finally:
        set_read_only(path, False)


def test_a_read_only_or_disabled_folder_is_refused(world: SongWorld) -> None:
    world.put("song.mp3")
    world.scan()
    roots = RootsRepo(world.db)
    roots.set_read_only(world.root().id, True)
    refused(world, "song.mp3", "root_read_only")
    roots.set_read_only(world.root().id, False)
    roots.set_enabled(world.root().id, False)
    refused(world, "song.mp3", "root_disabled")


def test_a_hard_linked_file_is_refused(world: SongWorld) -> None:
    """The other name would keep the old tags, and the two would drift apart."""
    path = world.put("song.mp3")
    os.link(path, world.folder / "other name.mp3")
    world.scan()
    refused(world, "song.mp3", "hard_link")


def test_other_formats_and_wrong_names_are_refused(world: SongWorld) -> None:
    world.put("song.wav", "song.wav")
    world.put("really flac.mp3", "song.flac")
    world.put("really mp3.ogg", "song.mp3")
    world.write("noise.mp3", b"\0" * 5000)
    world.scan()
    refused(world, "song.wav", "unsupported")
    refused(world, "really flac.mp3", "unsupported")
    refused(world, "really mp3.ogg", "unsupported")
    refused(world, "noise.mp3", "unreadable")


@pytest.mark.parametrize("text", ["", " a", "a ", "a\nb", "a\0b", "\ud800", "x" * 1001])
def test_text_that_could_not_be_read_back_is_refused(world: SongWorld, text: str) -> None:
    world.put("song.mp3")
    world.scan()
    refused(world, "song.mp3", "bad_text", artist=text)


def test_an_unknown_field_and_no_change_are_refused(world: SongWorld) -> None:
    world.put("song.mp3")
    world.scan()
    refused(world, "song.mp3", "bad_text", composer="X")
    refused(world, "song.mp3", "no_change", artist="Old artist", genre="Rock", album_artist=None)


def test_text_a_format_cannot_hold_is_refused(world: SongWorld) -> None:
    """MP4 stores track numbers as numbers: "03" and "A1" would come back as something else."""
    world.put("song.m4a")
    world.scan()
    refused(world, "song.m4a", "not_written", track="03")
    refused(world, "song.m4a", "not_written", track="A1")


def test_a_refusal_does_not_stop_the_others(world: SongWorld) -> None:
    world.put("song.mp3")
    world.put("song.flac")
    world.scan()
    world.path("song.mp3").write_bytes(b"changed")
    report = world.retag(world.edit("song.mp3", artist="A"), world.edit("song.flac", artist="A"))
    assert [r.state for r in report.results] == [OpState.SKIPPED, OpState.DONE]
    assert report.state is SessionState.PARTIAL


def test_ffmpeg_missing(world: SongWorld) -> None:
    world.put("song.mp3")
    world.scan()
    before = everything_below(world.root().path)
    ffmpeg.configure(ffmpeg=str(world.folder / "nothing-here"))
    try:
        with pytest.raises(ReaderError, match="was not found") as caught:
            world.fix("song.mp3", artist="A")
        assert caught.value.kind == "unavailable"
    finally:
        ffmpeg.configure()
    assert everything_below(world.root().path) == before
    assert OpLogRepo(world.db).list_sessions() == []


def test_undo_works_without_ffmpeg(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    original = path.read_bytes()
    world.fix("song.mp3", artist="A")
    ffmpeg.configure(ffmpeg=str(world.folder / "no"), ffprobe=str(world.folder / "no"))
    try:
        assert world.undo().state is SessionState.DONE
    finally:
        ffmpeg.configure()
    assert path.read_bytes() == original
    assert world.metadata("song.mp3") is None  # read by the next pass, never stale


# --- trouble on the way ---------------------------------------------------------------

Write = Callable[..., None]


def instead_of_writing(monkeypatch: pytest.MonkeyPatch, fake: Callable[..., None]) -> None:
    """Replace the writing of the copy by ``fake(real, path, output, ...)``."""
    real = retag._write_copy

    def hooked(*args: Any, **kwargs: Any) -> None:
        fake(lambda *a: real(*a, **kwargs), *args)

    monkeypatch.setattr(retag, "_write_copy", hooked)


def test_a_full_disk_stops_the_session_and_leaves_nothing(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.put("song.mp3")
    world.put("song.flac")
    world.scan()
    before = world.files()

    def fill_the_disk(real: Write, path: Path, output: Path, *_: object) -> None:
        output.write_bytes(path.read_bytes()[:1000])
        raise fsops.DiskFull("No space left on device")

    instead_of_writing(monkeypatch, fill_the_disk)
    report = world.retag(world.edit("song.mp3", artist="A"), world.edit("song.flac", artist="A"))
    [result] = report.results
    assert (result.state, result.code) == (OpState.FAILED, retag.DISK_FULL)
    assert report.stopped is not None and report.not_reached == 1
    assert world.files() == before and world.quarantined() == []
    world.nothing_left_over()


@pytest.mark.parametrize("name", ["song.mp3", "song.flac"])
def test_trouble_in_the_middle_of_writing(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The writer of MediaSift itself: a disk that fills up, a broken one, and a cancel."""
    world.put(name)
    world.scan()
    before, token = world.files(), CancelToken()
    real = tagfile._chunks
    written: list[int] = []

    def break_with(trouble: Callable[[], None]) -> None:
        def chunks(file: Any, start: int, stop: int, check: Any) -> Iterator[bytes]:
            monkeypatch.setattr(tagfile, "_CHUNK", 1000)
            for number, chunk in enumerate(real(file, start, stop, check)):
                if number == 3 and any(is_temp_name(p.name) for p in world.path("").iterdir()):
                    trouble()
                written.append(number)
                yield chunk

        monkeypatch.setattr(tagfile, "_chunks", chunks)

    def fail(number: int) -> Callable[[], None]:
        def trouble() -> None:
            raise OSError(number, os.strerror(number))

        return trouble

    break_with(fail(errno.ENOSPC))
    report = world.retag(world.edit(name, artist="A"))
    assert [r.code for r in report.results] == [retag.DISK_FULL] and report.stopped
    break_with(fail(errno.EIO))
    [result] = world.retag(world.edit(name, artist="A")).results
    assert (result.state, result.code) == (OpState.FAILED, None)
    break_with(token.cancel)
    report = world.retag(world.edit(name, artist="A"), job=JobContext(token))
    assert report.state is SessionState.CANCELLED and report.results == ()
    assert written and world.files() == before and world.quarantined() == []
    world.nothing_left_over()


def test_no_room_is_seen_before_anything_is_written(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.put("song.mp3")
    world.scan()

    class Usage:
        free = 1000

    monkeypatch.setattr(retag.shutil, "disk_usage", lambda _: Usage)
    instead_of_writing(monkeypatch, lambda *_: pytest.fail("nothing may be written"))
    assert world.fix("song.mp3", artist="A").code == retag.DISK_FULL


def test_cancelling_half_way_keeps_what_was_done(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.mp3", "b.mp3", "c.mp3"):
        world.put(name, "song.mp3")
    world.scan()
    before = world.files()
    token = CancelToken()

    def cancel_in_the_second(real: Write, path: Path, *args: object) -> None:
        if path.name == "b.mp3":
            token.cancel()
        real(path, *args)

    instead_of_writing(monkeypatch, cancel_in_the_second)
    edits = [world.edit(name, artist="A") for name in ("a.mp3", "b.mp3", "c.mp3")]
    report = world.retag(*edits, job=JobContext(token))
    assert report.state is SessionState.CANCELLED
    assert [r.state for r in report.results] == [OpState.DONE] and report.not_reached == 2
    now = world.files()
    assert now["a.mp3"] != before["a.mp3"]
    assert (now["b.mp3"], now["c.mp3"]) == (before["b.mp3"], before["c.mp3"])
    world.nothing_left_over()
    world.undo()
    assert world.files() == before


def test_a_taken_quarantine_name_is_never_overwritten(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = world.put("song.mp3")
    world.scan()
    original = path.read_bytes()
    monkeypatch.setattr(retag, "new_folder_name", lambda _: "session")
    taken = world.path(f"{QUARANTINE_FOLDER}/session/song.mp3")
    taken.parent.mkdir(parents=True)
    taken.write_bytes(b"somebody else's")
    assert world.fix("song.mp3", artist="A").state is OpState.DONE
    assert taken.read_bytes() == b"somebody else's"
    assert (taken.parent / "song (2).mp3").read_bytes() == original
    world.undo()
    assert path.read_bytes() == original and taken.read_bytes() == b"somebody else's"


def test_a_name_taken_at_the_last_moment_moves_nothing(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = world.put("song.mp3")
    world.scan()
    original = path.read_bytes()
    real = retag.carry_out

    def take_the_place(swap: retag.Swap) -> object:
        swap.away.write_bytes(b"somebody else's")
        return real(swap)

    monkeypatch.setattr(retag, "carry_out", take_the_place)
    result = world.fix("song.mp3", artist="A")
    assert (result.state, result.code) == (OpState.SKIPPED, "target_exists")
    assert path.read_bytes() == original and world.quarantined() == [b"somebody else's"]
    world.nothing_left_over()


def second_move_fails(
    monkeypatch: pytest.MonkeyPatch, *, then: Callable[[Path, Path], None] | None = None
) -> None:
    real = fsops.move_no_replace
    calls: list[int] = []

    def hooked(src: Path, dst: Path, expected: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            if then is not None:
                then(src, dst)
            raise fsops.ActionError("the system refused")
        return real(src, dst, expected)

    monkeypatch.setattr(fsops, "move_no_replace", hooked)


def test_when_the_second_move_fails_the_original_goes_back(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = world.put("song.mp3")
    world.scan()
    original, row = path.read_bytes(), world.record("song.mp3")
    second_move_fails(monkeypatch)
    result = world.fix("song.mp3", artist="A")
    assert result.state is OpState.FAILED and "refused" in result.message
    assert path.read_bytes() == original and world.quarantined() == []
    assert world.record("song.mp3") == row
    world.nothing_left_over()


def test_a_stranger_in_the_place_is_kept_and_the_original_reported(
    world: SongWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = world.put("song.mp3")
    world.scan()
    original = path.read_bytes()

    def stranger(_src: Path, dst: Path) -> None:
        dst.write_bytes(b"stranger")

    second_move_fails(monkeypatch, then=stranger)
    report = world.retag(world.edit("song.mp3", artist="A"))
    [result] = report.results
    assert result.state is OpState.NEEDS_ATTENTION
    assert result.where is not None and result.where.read_bytes() == original
    assert path.read_bytes() == b"stranger"
    assert any("new tags" in problem for problem in report.problems)


# --- undo that must not happen --------------------------------------------------------


def test_undo_leaves_a_file_that_was_edited_since(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.put("song.flac")
    world.scan()
    original = path.read_bytes()
    report = world.retag(world.edit("song.mp3", artist="A"), world.edit("song.flac", artist="A"))
    path.write_bytes(b"my own edit")
    undone = world.undo()
    assert [(r.state, r.code) for r in undone.results] == [
        (OpState.DONE, None),
        (OpState.NEEDS_ATTENTION, "stored_changed"),
    ]
    assert path.read_bytes() == b"my own edit" and original in world.quarantined()
    assert report.session_id is not None
    session = OpLogRepo(world.db).get_session(report.session_id)
    assert session.state is SessionState.PARTIALLY_UNDONE


def test_undo_needs_the_original_unchanged(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    [result] = world.retag(world.edit("song.mp3", artist="A")).results
    tagged = path.read_bytes()
    assert result.operation_id is not None
    stored = OpLogRepo(world.db).get_operation(result.operation_id).dst
    assert stored is not None
    for spoil in (lambda: stored.write_bytes(b"spoiled"), stored.unlink):
        spoil()
        [undone] = world.undo().results
        assert undone.state is OpState.NEEDS_ATTENTION
        assert path.read_bytes() == tagged


def test_undo_after_the_folder_was_made_read_only(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    original = path.read_bytes()
    world.fix("song.mp3", artist="A")
    RootsRepo(world.db).set_read_only(world.root().id, True)
    [undone] = world.undo().results
    assert (undone.state, undone.code) == (OpState.SKIPPED, "root_read_only")
    RootsRepo(world.db).set_read_only(world.root().id, False)
    world.undo()
    assert path.read_bytes() == original


@pytest.mark.parametrize("copy", [False, True])
def test_undo_of_a_file_organized_since(world: SongWorld, copy: bool) -> None:
    """Refused while the file is elsewhere; undoing organizing first makes it work."""
    path = world.put("in/song.mp3")
    world.scan()
    before = world.files()
    fixed = world.retag(world.edit("in/song.mp3", artist="A"))
    organized = world.organize(copy=copy)
    assert len(organized.done) == 1 and not path.exists()
    world.reopen()

    [refusal] = world.undo(fixed.session_id).results
    assert (refusal.state, refusal.code) == (OpState.SKIPPED, "moved_since")
    assert "undo that first" in refusal.message and not path.exists()

    world.undo(organized.session_id)
    assert path.exists()
    assert world.undo(fixed.session_id).state is SessionState.DONE
    assert world.files() == before
    assert world.record("in/song.mp3").status is FileStatus.PRESENT


def test_two_fixes_of_one_file_are_undone_newest_first(world: SongWorld) -> None:
    path = world.put("song.mp3")
    world.scan()
    original = path.read_bytes()
    first = world.retag(world.edit("song.mp3", artist="A"), world.edit("song.mp3", artist="B"))
    assert len(first.done) == 2
    second = world.retag(world.edit("song.mp3", artist="C"))
    [early] = world.undo(first.session_id).results[:1]
    assert early.code == "stored_changed" and world.tags("song.mp3")["artist"] == "C"
    world.undo(second.session_id)
    assert world.tags("song.mp3")["artist"] == "B"
    assert world.undo(first.session_id).state is SessionState.DONE
    assert path.read_bytes() == original


@pytest.mark.skipif(sys.platform != "win32", reason="attributes and creation times of Windows")
@pytest.mark.parametrize("name", ["song.mp3", "song.m4a"])
def test_a_hidden_file_stays_hidden_and_as_old_as_it_was(world: SongWorld, name: str) -> None:
    import ctypes

    path = world.put(name)
    world.put("seen.mp3")
    world.scan()
    kernel = ctypes.WinDLL("kernel32")
    hidden, system, normal = 0x2, 0x4, 0x80
    assert kernel.SetFileAttributesW(str(path), hidden | system)
    assert kernel.SetFileAttributesW(str(world.path("seen.mp3")), normal)
    before = path.stat()
    time.sleep(0.05)
    results = world.retag(world.edit(name, artist="A"), world.edit("seen.mp3", artist="A")).results
    assert [r.state for r in results] == [OpState.DONE] * 2, results
    after = path.stat()
    assert after.st_file_attributes & (hidden | system | normal) == hidden | system
    assert after.st_ctime_ns == before.st_ctime_ns and after.st_mtime_ns == before.st_mtime_ns
    assert world.path("seen.mp3").stat().st_file_attributes & (hidden | system) == 0
    world.undo()
    assert path.stat().st_file_attributes & (hidden | system) == hidden | system


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such permissions")
def test_permissions_are_kept(world: SongWorld) -> None:
    path = world.put("song.mp3")
    path.chmod(0o640)
    world.scan()
    assert world.fix("song.mp3", artist="A").state is OpState.DONE
    assert path.stat().st_mode & 0o777 == 0o640


def test_an_edit_takes_any_mapping(world: SongWorld) -> None:
    world.put("song.mp3")
    world.scan()
    changes: Mapping[str, str | None] = {"title": "T"}
    [result] = world.retag(TagEdit(world.record("song.mp3").id, changes)).results
    assert result.changes == changes and result.state is OpState.DONE
