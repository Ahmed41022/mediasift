"""Safety of organizing music: the real mover and undo on plans made from tags."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mediasift.db.oplog import SessionState
from mediasift.organize.plan import CASE_ONLY
from tests.actions.move_kit import everything_below, temp_copies
from tests.actions.test_plan_world import MTIME
from tests.organize.music_kit import MusicWorld

BOTH = pytest.mark.parametrize("copy", [False, True], ids=["rename", "copy"])
SONGS: dict[str, dict[str, Any] | None] = {
    "in/a.mp3": {"artist": "فيروز", "album": "أندلسيات", "title": "لما بدا", "track": "1/2"},
    "in/b.MP3": {"artist": "فيروز ", "album": "أندلسيات", "title": "يا من", "track": "2/2"},
    "in/c.flac": {"artist": "AC/DC", "album": "...And CON", "title": "😀" * 200, "track": "٣"},
    "phone/note.opus": {},
    "phone/unread.mp3": None,
}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MusicWorld]:
    made = MusicWorld(tmp_path)
    yield made
    made.close()


def test_a_dry_run_changes_nothing(world: MusicWorld) -> None:
    world.songs(SONGS)
    world.write("sorted/فيروز/أندلسيات/01 لما بدا.mp3", b"already there")
    before = everything_below(world.root().path)
    plan = world.music_plan()
    assert plan == world.music_plan()
    assert everything_below(world.root().path) == before
    assert world.count_rows("op_sessions") == world.count_rows("operations") == 0
    assert world.places(plan)["in/a.mp3"] == "فيروز/أندلسيات/01 لما بدا (2).mp3"


@BOTH
def test_organize_then_undo_is_the_identity(world: MusicWorld, copy: bool) -> None:
    world.songs(SONGS)
    before, ids = world.files(), world.ids()
    plan = world.music_plan()
    report = world.organize(plan, copy=copy)
    assert report.state is SessionState.DONE and len(report.done) == 3
    after = world.files()
    assert {"phone/note.opus", "phone/unread.mp3"} < set(after)
    assert set(after) - set(before) == {f"sorted/{p}" for p in world.places(plan).values()}
    assert sorted(after.values()) == sorted(before.values())  # same bytes, same times

    # What was moved is found again by a scan, and is in its place for the next plan.
    scan = world.scan()
    assert (scan.new, scan.missing, scan.changed) == (0, 0, 0)
    assert world.music_plan().moves == ()

    undone = world.undo()
    assert undone.state is SessionState.DONE and undone.renamed == []
    assert world.files() == before and world.ids() == ids
    assert temp_copies(world.folder) == []


@BOTH
def test_a_file_changed_since_the_plan_is_skipped(world: MusicWorld, copy: bool) -> None:
    world.songs(SONGS)
    plan = world.music_plan()
    path = world.path("in/a.mp3")
    path.write_bytes(b"new tags were written")
    os.utime(path, ns=(MTIME + 10**9, MTIME + 10**9))
    report = world.organize(plan, copy=copy)
    assert [(r.source.name, r.code) for r in report.skipped] == [("a.mp3", "changed")]
    assert len(report.done) == 2
    assert path.read_bytes() == b"new tags were written"


def test_tags_of_an_older_file_are_not_used(world: MusicWorld) -> None:
    world.songs(SONGS)
    world.write("in/a.mp3", b"another song now", mtime_ns=MTIME + 10**9)
    world.scan()
    plan = world.music_plan()
    assert "in/a.mp3" not in world.places(plan)
    assert "a.mp3" in {r.path.name for r in plan.refused if r.code == "tags_unread"}


def test_a_read_only_root_is_refused(world: MusicWorld) -> None:
    world.songs(SONGS)
    world.songs({"old.mp3": {"artist": "A", "title": "T"}}, root="archive")
    plan = world.music_plan()
    world.db.execute("UPDATE roots SET read_only = 1 WHERE id = ?", (world.root("archive").id,))
    refused = world.music_plan()
    assert "root_read_only" in {r.code for r in refused.refused}
    assert "old.mp3" not in world.places(refused)
    # A plan made before the folder became read-only does not move its files either.
    report = world.organize(plan)
    assert [(r.source.name, r.code) for r in report.skipped] == [("old.mp3", "root_read_only")]
    assert world.path("old.mp3", "archive").exists()


@BOTH
def test_songs_with_the_same_tags_get_numbers(world: MusicWorld, copy: bool) -> None:
    same = {"artist": "A", "album": "B", "title": "T", "track": "1"}
    world.songs({"x/1.mp3": same, "y/2.mp3": same, "z/3.MP3": same, "z/4.flac": same})
    world.write("sorted/A/B/01 T.mp3", b"was there first")
    contents = sorted(digest for digest, _ in world.files().values())
    plan = world.music_plan()
    assert sorted(world.places(plan).values()) == [
        "A/B/01 T (2).mp3",
        "A/B/01 T (3).mp3",
        "A/B/01 T (4).mp3",
        "A/B/01 T.flac",
    ]
    report = world.organize(plan, copy=copy)
    assert len(report.done) == 4
    assert world.path("sorted/A/B/01 T.mp3").read_bytes() == b"was there first"
    assert sorted(digest for digest, _ in world.files().values()) == contents


def test_a_file_that_appears_after_the_plan_is_not_overwritten(world: MusicWorld) -> None:
    world.songs({"1.mp3": {"artist": "A", "album": "B", "title": "T"}})
    plan = world.music_plan()
    world.write("sorted/A/B/T.mp3", b"newcomer")
    report = world.organize(plan)
    assert [r.code for r in report.skipped] == ["target_exists"]
    assert world.path("sorted/A/B/T.mp3").read_bytes() == b"newcomer"
    assert world.path("1.mp3").exists()


def test_names_equal_on_windows_only(world: MusicWorld) -> None:
    """Titles that differ in case are two songs: neither replaces the other on any system."""
    tags = {"artist": "A", "album": "B"}
    world.songs({"1.mp3": {**tags, "title": "Song"}, "2.mp3": {**tags, "title": "SONG"}})
    plan = world.music_plan()
    assert world.places(plan) == {"1.mp3": "A/B/Song.mp3", "2.mp3": "A/B/SONG (2).mp3"}
    assert len(world.organize(plan).done) == 2
    assert len([rel for rel in world.files() if rel.startswith("sorted/")]) == 2


def test_a_title_that_changes_only_in_case(world: MusicWorld) -> None:
    world.songs({"sorted/A/B/song.mp3": {"artist": "A", "album": "B", "title": "Song"}})
    [planned] = world.music_plan().files
    if world.root().case_sensitive:
        assert planned.destination.name == "Song.mp3" and not planned.in_place
        assert len(world.organize(world.music_plan()).done) == 1
    else:
        assert planned.in_place and planned.note == CASE_ONLY
