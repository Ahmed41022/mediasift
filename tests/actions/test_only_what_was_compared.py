"""A file that was never compared never moves, and MediaSift's own work does not hide a file.

A member of a group is a file as it was at the search. When something else lies in its place, by
size or time, or by tags that MediaSift wrote, it is no member until it is back as it was.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.actions.importing import ImportItem, import_files
from mediasift.actions.recovery import recover
from mediasift.core import paths
from mediasift.core.types import Choice, DecisionSource, MatchGroup, MatchKind, MatchMember
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from tests.actions.move_kit import MoveWorld
from tests.actions.retag_kit import SongWorld, remember_answers
from tests.actions.test_plan_world import MTIME, World
from tests.actions.test_retag_recovery import AFTER_LOGGING, UNDO_STEPS, Hook, crash
from tests.media.ffmpeg_util import requires_ffmpeg

CENTRE = "centre.jpg"
KEEP, REMOVE = Choice.KEEP, Choice.REMOVE


def store(world: World, kind: MatchKind, rels: list[str]) -> int:
    """One group of these files; the first is the centre. The search is not what is tested."""
    members = tuple(
        MatchMember(world.record(rel).id, float(n), {} if n else {"centre": True})
        for n, rel in enumerate(rels)
    )
    group = MatchGroup(kind, members, reclaimable_bytes=1)
    params = {"burst_seconds": 10}
    MatchesRepo(world.db).replace_run(
        kind, [group], matcher="test", matcher_version=1, params=params
    )
    return MatchesRepo(world.db).stored_groups(kind)[0].id


def decide(world: World, group: int, choices: dict[str, Choice], source: DecisionSource) -> None:
    MatchesRepo(world.db).set_decisions(
        Decision(group, world.record(rel).id, choice, source) for rel, choice in choices.items()
    )


def shown(world: World, kind: MatchKind) -> list[str]:
    """The members of the one group of a kind, by name; empty when it is not shown."""
    groups = list(MatchesRepo(world.db).iter_groups(kind))
    records = FilesRepo(world.db).get_many(m.file_id for group in groups for m in group.members)
    return [records[m.file_id].rel_path.name for group in groups for m in group.members]


# --- the plan, in every kind ----------------------------------------------------------


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    for rel in (CENTRE, "b.jpg", "c.jpg", "d.jpg"):
        made.write(rel, b"the same in all")
    made.scan()
    yield made
    made.close()


@pytest.mark.parametrize("source", list(DecisionSource))
@pytest.mark.parametrize("kind", list(MatchKind))
def test_a_changed_file_is_never_planned(
    world: World, kind: MatchKind, source: DecisionSource
) -> None:
    group = store(world, kind, [CENTRE, "b.jpg", "c.jpg", "d.jpg"])
    decide(world, group, {CENTRE: KEEP, "b.jpg": REMOVE, "c.jpg": REMOVE}, source)
    assert {i.file.rel_path.name for i in world.plan(kind=kind).items} == {"b.jpg", "c.jpg"}

    world.write("b.jpg", b"another one", mtime_ns=MTIME)
    world.scan()
    plan = world.plan(kind=kind)
    assert [i.file.rel_path.name for i in plan.items] == ["c.jpg"]
    assert [w.code for w in plan.warnings] == ["changed"]
    assert shown(world, kind) == [CENTRE, "c.jpg", "d.jpg"]
    report = world.apply(plan)
    assert [r.path.name for r in report.done] == ["c.jpg"]
    assert world.path("b.jpg").read_bytes() == b"another one"
    world.undo()

    world.write("b.jpg", b"the same in all")  # as it was
    world.scan()
    assert {i.file.rel_path.name for i in world.plan(kind=kind).items} == {"b.jpg", "c.jpg"}


@pytest.mark.parametrize("how", ["content", "size and content", "time"])
@pytest.mark.parametrize("source", list(DecisionSource))
@pytest.mark.parametrize("kind", list(MatchKind))
def test_nothing_goes_for_a_kept_file_that_changed(
    world: World, kind: MatchKind, source: DecisionSource, how: str
) -> None:
    group = store(world, kind, [CENTRE, "b.jpg", "c.jpg", "d.jpg"])
    decide(world, group, {CENTRE: KEEP, "b.jpg": REMOVE}, source)
    data = {"content": b"THE SAME IN ALL", "size and content": b"other", "time": b"the same in all"}
    world.write(CENTRE, data[how], mtime_ns=MTIME + 10**9 * (how != "size and content"))
    world.scan()
    plan = world.plan(kind=kind)
    assert (plan.items, plan.refused_groups) == ((), (group,))
    assert [w.code for w in plan.warnings] == ["keeper_unverifiable"]


def test_a_new_file_in_the_place_of_a_removed_one_stays(world: World) -> None:
    """After an apply another picture gets the freed name: the old decision is not about it."""
    kind = MatchKind.SIMILAR_IMAGE
    group = store(world, kind, [CENTRE, "b.jpg", "c.jpg"])
    decide(world, group, {CENTRE: KEEP, "b.jpg": REMOVE}, DecisionSource.USER)
    assert len(world.apply(world.plan(kind=kind)).done) == 1
    world.write("b.jpg", b"a new picture", mtime_ns=MTIME + 5)
    world.scan()
    assert shown(world, kind) == [CENTRE, "c.jpg"]
    assert world.plan(kind=kind).items == ()


# --- our own work ---------------------------------------------------------------------


@pytest.mark.parametrize("copy", [False, True], ids=["same volume", "another volume"])
def test_organizing_hides_nothing(tmp_path: Path, copy: bool) -> None:
    world = MoveWorld(tmp_path)
    try:
        for n, rel in enumerate(("a.jpg", "b.jpg", "x/c.jpg")):
            world.write(rel, b"same", mtime_ns=MTIME + n * 1_234_567)
        world.index()
        before = _groups(world)
        assert len(before[0][0]) == 3
        assert len(world.organize(copy=copy).done) == 3
        assert _groups(world) == before
        world.scan()
        assert _groups(world) == before
        world.undo()
        assert _groups(world) == before
        world.scan()
        assert _groups(world) == before
    finally:
        world.close()


def _groups(world: World) -> list[tuple[list[int], int]]:
    found = MatchesRepo(world.db).iter_groups()
    return [([m.file_id for m in g.members], g.reclaimable_bytes) for g in found]


def test_a_move_that_a_scan_finds_and_an_import_hide_nothing(world: World) -> None:
    world.match()
    before = _groups(world)
    target = world.path("moved/b2.jpg")
    target.parent.mkdir()
    world.path("b.jpg").rename(target)
    assert world.scan().moved == 1
    assert _groups(world) == before
    source = world.folder / "card" / "new.jpg"
    source.parent.mkdir()
    source.write_bytes(b"the same in all")
    item = ImportItem(source, world.path("new.jpg"), world.root().id, paths.signature(source))
    report = import_files(world.db, [item], source=source.parent)
    assert len(report.done) == 1
    assert _groups(world) == before
    world.scan()
    assert _groups(world) == before


# --- fixed tags -----------------------------------------------------------------------

SOUNDS = (MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE)
RELS = ["a.mp3", "b.mp3", "c.mp3"]


@pytest.fixture
def songs_world(
    tmp_path: Path, songs: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SongWorld]:
    remember_answers(monkeypatch)
    made = SongWorld(tmp_path, songs)
    for rel, source in zip(RELS, ("song.mp3", "other.mp3", "plain-song.mp3"), strict=True):
        made.put(rel, source)
    made.scan()
    for kind in (MatchKind.EXACT, MatchKind.AUDIO_TAGS, *SOUNDS):
        store(made, kind, RELS)
    yield made
    made.close()


def expect_fixed(world: SongWorld, fixed: set[str]) -> None:
    """Groups of the sound hold all files; the others lack those that got other tags."""
    left = [rel for rel in RELS if rel not in fixed]
    for kind in SOUNDS:
        assert shown(world, kind) == RELS
    assert shown(world, MatchKind.EXACT) == (left if len(left) > 1 else [])
    # What is left of the hint is in a group by sound, which says more.
    assert shown(world, MatchKind.AUDIO_TAGS) == ([] if fixed else RELS)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_fixed_tags_keep_a_file_in_the_groups_of_its_sound_only(songs_world: SongWorld) -> None:
    world = songs_world
    world.fix("a.mp3", title="One")
    expect_fixed(world, {"a.mp3"})
    world.scan()
    expect_fixed(world, {"a.mp3"})
    world.fix("a.mp3", title="Two")
    world.undo()  # back to the first edit, not to the original
    expect_fixed(world, {"a.mp3"})
    world.undo()
    expect_fixed(world, set())
    world.scan()
    expect_fixed(world, set())


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_new_tags_of_the_same_size_and_time_are_still_told_apart(songs_world: SongWorld) -> None:
    """ID3 tags have room to spare, so a fixed file often has the size and time it had."""
    world = songs_world
    world.fix("a.mp3", title="One")
    first = world.record("a.mp3").signature
    store(world, MatchKind.EXACT, RELS)
    world.fix("a.mp3", title="Two")
    assert world.record("a.mp3").signature.same_content_state(first)
    assert shown(world, MatchKind.EXACT) == ["b.mp3", "c.mp3"]
    world.undo()
    assert shown(world, MatchKind.EXACT) == RELS
    world.fix("a.mp3", title="Six")
    assert shown(world, MatchKind.EXACT) == ["b.mp3", "c.mp3"]  # not that search's edit


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_a_song_that_somebody_else_changed_is_in_no_group(songs_world: SongWorld) -> None:
    world = songs_world
    world.put("a.mp3", "other.mp3", mtime_ns=MTIME + 10**9)
    world.scan()
    assert shown(world, MatchKind.SIMILAR_AUDIO) == []  # it was the centre
    world.fix("a.mp3", title="One")  # our own change does not make it a compared one
    assert shown(world, MatchKind.SIMILAR_AUDIO) == []


def fix_two(world: SongWorld) -> None:
    world.retag(*(world.edit(rel, title=f"Title of {rel}") for rel in RELS[:2]))


@pytest.mark.ffmpeg
@requires_ffmpeg
@pytest.mark.parametrize("step", AFTER_LOGGING)
def test_groups_are_right_after_a_crash_while_fixing_tags(
    songs_world: SongWorld, step: str
) -> None:
    hook, _, second_done = AFTER_LOGGING[step]
    crash(songs_world, hook, lambda: fix_two(songs_world))
    recover(songs_world.db)
    expect_fixed(songs_world, {"a.mp3", "b.mp3"} if second_done else {"a.mp3"})
    songs_world.undo()
    expect_fixed(songs_world, set())


@pytest.mark.ffmpeg
@requires_ffmpeg
@pytest.mark.parametrize("step", UNDO_STEPS)
def test_groups_are_right_after_a_crash_while_undoing(songs_world: SongWorld, step: str) -> None:
    hook: Hook = UNDO_STEPS[step][0]
    fix_two(songs_world)
    crash(songs_world, hook, songs_world.undo)
    recover(songs_world.db)
    still = {rel for rel in RELS if songs_world.tags(rel).get("title") == f"Title of {rel}"}
    expect_fixed(songs_world, still)
    if still:
        songs_world.undo()
    expect_fixed(songs_world, set())
