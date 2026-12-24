"""The planner: decisions become an immutable plan, and a dry run changes nothing."""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.core.types import (
    Choice,
    DecisionSource,
    MatchGroup,
    MatchKind,
    MatchMember,
)
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.roots import RootsRepo
from tests.actions.test_plan_world import World, snapshot


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


def codes(plan: object) -> list[str]:
    return [w.code for w in plan.warnings]  # type: ignore[attr-defined]


def three_copies(world: World) -> None:
    for rel in ("keep.jpg", "sub/copy1.jpg", "sub/copy2.jpg"):
        world.write(rel, b"same content")
    world.write("other.jpg", b"different")
    world.index()


# --- dry run ------------------------------------------------------------------------


def test_dry_run_changes_nothing_on_disk_or_in_the_log(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy1.jpg", "sub/copy2.jpg")
    before = snapshot(world.folder / "photos")
    plan = world.plan()
    assert [item.file.rel_path.as_posix() for item in plan.items] == [
        "sub/copy1.jpg",
        "sub/copy2.jpg",
    ]
    assert snapshot(world.folder / "photos") == before
    assert not (world.root().path / QUARANTINE_FOLDER).exists()
    assert world.count_rows("op_sessions") == 0
    assert world.count_rows("operations") == 0


def test_dry_run_reports_space_destinations_and_keepers(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy1.jpg", "sub/copy2.jpg")
    plan = world.plan()
    assert plan.bytes_freed == 2 * len(b"same content")
    assert plan.groups == 1 and plan.file_count == 2
    quarantine = world.root().path / QUARANTINE_FOLDER
    for item in plan.items:
        assert item.destination.is_relative_to(quarantine)
        assert [k.record.rel_path.as_posix() for k in item.keepers] == ["keep.jpg"]
        assert item.keepers[0].full_hash == item.full_hash
        assert item.backend == "quarantine"


def test_plans_are_deterministic_and_immutable(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy2.jpg", "sub/copy1.jpg")
    first, second = world.plan(), world.plan()
    assert first == second
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.items[0].frees = 0  # type: ignore[misc]


def test_only_remove_decisions_act(world: World) -> None:
    three_copies(world)
    world.decide({"keep.jpg": Choice.KEEP, "sub/copy1.jpg": Choice.UNDECIDED})
    assert world.plan().items == ()


def test_plan_limited_to_chosen_groups(world: World) -> None:
    three_copies(world)
    world.write("x1.jpg", b"xx")
    world.write("x2.jpg", b"xx")
    world.index()
    world.keep_first("keep.jpg", "sub/copy1.jpg")
    world.keep_first("x1.jpg", "x2.jpg")
    group = MatchesRepo(world.db).groups_of_file(world.record("x2.jpg").id)
    plan = world.plan(group_ids=group)
    assert [item.file.rel_path.as_posix() for item in plan.items] == ["x2.jpg"]


# --- refusals -----------------------------------------------------------------------


def test_group_without_keeper_is_refused(world: World) -> None:
    three_copies(world)
    world.decide(dict.fromkeys(("keep.jpg", "sub/copy1.jpg", "sub/copy2.jpg"), Choice.REMOVE))
    plan = world.plan()
    assert plan.items == ()
    assert codes(plan) == ["no_keeper"]
    assert len(plan.refused_groups) == 1


def test_keeper_that_is_missing_does_not_count(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy1.jpg")
    world.path("keep.jpg").unlink()
    world.scan()
    plan = world.plan()
    assert plan.items == ()
    assert codes(plan) == ["no_keeper"]


def test_a_suggestion_for_a_kept_file_that_is_gone_is_not_carried_out(world: World) -> None:
    """The best raw file and the best developed picture were kept for a third one. When one of
    the two is gone, nobody has said that the other may stand for it."""
    for rel in ("raw.dng", "best.jpg", "small.jpg", "tiny.jpg"):
        world.write(rel, rel.encode())
    world.scan()
    ids = {rel: world.record(rel).id for rel in ("raw.dng", "best.jpg", "small.jpg", "tiny.jpg")}
    matches = MatchesRepo(world.db)
    centre = MatchMember(ids["raw.dng"], evidence={"centre": True})
    members = (centre, *(MatchMember(ids[rel]) for rel in ("best.jpg", "small.jpg", "tiny.jpg")))
    kind = MatchKind.SIMILAR_IMAGE
    matches.replace_run(kind, [MatchGroup(kind, members)], matcher="test", matcher_version=1)
    (group,) = matches.iter_groups(kind)
    keep, remove, auto = Choice.KEEP, Choice.REMOVE, DecisionSource.AUTO
    matches.set_decisions(
        [
            Decision(group.id, ids["raw.dng"], keep, auto),
            Decision(group.id, ids["best.jpg"], keep, auto),
            Decision(group.id, ids["small.jpg"], remove, auto),
            Decision(group.id, ids["tiny.jpg"], remove, DecisionSource.USER),
        ]
    )
    assert len(world.plan(kind=kind).items) == 2
    world.path("best.jpg").unlink()
    world.scan()
    plan = world.plan(kind=kind)
    assert [item.file.id for item in plan.items] == [ids["tiny.jpg"]]  # the user said so
    assert codes(plan) == ["outdated"] and plan.refused_groups == (group.id,)
    # Without the centre the group is not shown at all, and nothing goes that nobody can see.
    world.write("best.jpg", b"best.jpg")
    world.scan()
    world.path("raw.dng").unlink()
    world.scan()
    plan = world.plan(kind=kind)
    assert (plan.items, codes(plan)) == ((), ["outdated"])


def test_a_file_that_is_gone_needs_no_warning(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy1.jpg", "sub/copy2.jpg")
    world.path("sub/copy1.jpg").unlink()
    world.scan()
    plan = world.plan()
    assert [i.file.rel_path.name for i in plan.items] == ["copy2.jpg"] and codes(plan) == []


def test_keeper_in_a_disabled_root_does_not_count(world: World) -> None:
    world.write("a.jpg", b"same")
    world.write("a.jpg", b"same", root="other")
    world.index()
    world.decide({"a.jpg": Choice.KEEP}, root="other")
    world.decide({"a.jpg": Choice.REMOVE})
    assert len(world.plan().items) == 1
    RootsRepo(world.db).set_enabled(world.root("other").id, False)
    assert codes(world.plan()) == ["no_keeper"]


def test_files_in_read_only_roots_are_not_planned(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy1.jpg")
    RootsRepo(world.db).set_read_only(world.root().id, True)
    plan = world.plan()
    assert plan.items == ()
    assert codes(plan) == ["root_read_only"]


def test_a_keeper_in_a_read_only_root_is_fine(world: World) -> None:
    world.write("a.jpg", b"same")
    world.write("a.jpg", b"same", root="archive")
    world.index()
    world.decide({"a.jpg": Choice.KEEP}, root="archive")
    world.decide({"a.jpg": Choice.REMOVE})
    RootsRepo(world.db).set_read_only(world.root("archive").id, True)
    assert [i.file.root_id for i in world.plan().items] == [world.root().id]


def test_conflicting_decisions_keep_the_file(world: World) -> None:
    for rel in ("a.jpg", "b.jpg", "c.jpg"):
        world.write(rel, rel.encode())
    world.scan()
    ids = {rel: world.record(rel).id for rel in ("a.jpg", "b.jpg", "c.jpg")}
    # Two similarity groups sharing b: removed in one, kept in the other.
    matches = MatchesRepo(world.db)
    groups = [
        MatchGroup(MatchKind.SIMILAR_IMAGE, (MatchMember(ids["a.jpg"]), MatchMember(ids["b.jpg"]))),
        MatchGroup(MatchKind.SIMILAR_IMAGE, (MatchMember(ids["b.jpg"]), MatchMember(ids["c.jpg"]))),
    ]
    matches.replace_run(MatchKind.SIMILAR_IMAGE, groups, matcher="test", matcher_version=1)
    first, second = sorted(g.id for g in matches.iter_groups(MatchKind.SIMILAR_IMAGE))
    user = DecisionSource.USER
    matches.set_decisions(
        [
            Decision(first, ids["a.jpg"], Choice.KEEP, user),
            Decision(first, ids["b.jpg"], Choice.REMOVE, user),
            Decision(second, ids["b.jpg"], Choice.KEEP, user),
            Decision(second, ids["c.jpg"], Choice.REMOVE, user),
        ]
    )
    plan = world.plan(kind=MatchKind.SIMILAR_IMAGE)
    assert [item.file.id for item in plan.items] == [ids["c.jpg"]]
    assert [k.record.id for k in plan.items[0].keepers] == [ids["b.jpg"]]
    assert codes(plan) == ["conflicting_decisions"]


def test_exact_keeper_with_other_content_is_not_trusted(world: World) -> None:
    three_copies(world)
    world.keep_first("keep.jpg", "sub/copy1.jpg")
    # The index is outdated: the keeper changed and was rescanned and hashed again.
    world.write("keep.jpg", b"same contenT", mtime_ns=1)
    world.scan()
    plan = world.plan()
    assert plan.items == ()
    assert codes(plan) == ["keeper_unverifiable"]


# --- hard links ---------------------------------------------------------------------


def linked(world: World) -> None:
    world.write("a.jpg", b"linked")
    os.link(world.path("a.jpg"), world.path("a-link.jpg"))
    world.write("copy.jpg", b"linked")
    world.index()


def test_hard_link_name_frees_nothing_and_is_skipped(world: World) -> None:
    linked(world)
    world.keep_first("copy.jpg", "a.jpg")
    plan = world.plan()
    assert plan.items == ()
    assert codes(plan) == ["hardlink_name"]


def test_hard_link_name_can_be_planned_freeing_nothing(world: World) -> None:
    linked(world)
    world.keep_first("copy.jpg", "a.jpg")
    plan = world.plan(hard_link_names=True)
    assert [i.file.rel_path.as_posix() for i in plan.items] == ["a.jpg"]
    assert plan.bytes_freed == 0


def test_all_names_of_a_file_free_it_once(world: World) -> None:
    linked(world)
    world.keep_first("copy.jpg", "a.jpg", "a-link.jpg")
    plan = world.plan()
    assert len(plan.items) == 2
    assert plan.bytes_freed == len(b"linked")


def test_hard_link_of_the_keeper_is_never_planned(world: World) -> None:
    linked(world)
    world.keep_first("a.jpg", "a-link.jpg", "copy.jpg")
    plan = world.plan(hard_link_names=True)
    assert [i.file.rel_path.as_posix() for i in plan.items] == ["copy.jpg"]
    assert codes(plan) == ["hardlink_of_keeper"]
    assert plan.bytes_freed == len(b"linked")
