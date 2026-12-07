"""The executor never leaves half a Live Photo: both halves are checked before either moves,
and a half that moved comes back when the other cannot follow.

Same layout as ``test_plan_pairs``: a Live Photo in folder A and a byte copy in folder B; the
plan removes B's still, which takes B's motion part with it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.actions.backends.base import RemovalRequest, RestoreRequest
from mediasift.actions.executor import PAIR_CODE, ExecutionReport, ItemResult
from mediasift.actions.recovery import recover
from mediasift.core.errors import ActionError, SafetyError
from mediasift.core.types import FileStatus
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionKind, SessionState
from tests.actions.conftest import set_read_only
from tests.actions.test_plan_world import Crash, World, stored_files
from tests.actions.test_recovery import REMOVE_CRASHES
from tests.media.phone import fake_live_photo, fake_movie, still_bytes

B_STILL, B_MOTION = "B/IMG_0001.JPG", "B/IMG_0001.MOV"
LATER = 1_700_000_000 * 10**9


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    fake_live_photo(made.root().path / "A", "IMG_0001").copy_to(made.root().path / "B")
    made.index()
    made.keep_first("A/IMG_0001.JPG", B_STILL)
    yield made
    made.close()


def by_name(report: ExecutionReport) -> dict[str, ItemResult]:
    return {result.path.name: result for result in report.results}


def both_in_place(world: World) -> None:
    for rel in (B_STILL, B_MOTION):
        assert world.path(rel).exists()
        assert world.record(rel).status is FileStatus.PRESENT


def remove_states(world: World, session_id: int | None) -> dict[str, OpState]:
    return {
        op.src.name: op.state
        for op in world.operations(session_id or 0)
        if op.action is OpAction.REMOVE
    }


def undo_sessions(world: World) -> list[int]:
    return [s.id for s in OpLogRepo(world.db).list_sessions(SessionKind.UNDO)]


# --- checked together ---------------------------------------------------------------


def change_motion(world: World) -> str:
    world.write(B_MOTION, fake_movie(9), mtime_ns=LATER)
    return "changed"


def protect_motion(world: World) -> str:
    set_read_only(world.path(B_MOTION))
    return "file_read_only"


@pytest.mark.parametrize("change", [change_motion, protect_motion])
def test_a_motion_part_that_fails_its_check_keeps_both(
    world: World, change: Callable[[World], str]
) -> None:
    plan = world.plan()
    assert len(plan.items) == 2
    code = change(world)
    before = world.snapshot()
    try:
        report = world.apply(plan)
    finally:
        set_read_only(world.path(B_MOTION), False)

    found = by_name(report)
    assert found["IMG_0001.MOV"].state is OpState.SKIPPED
    assert found["IMG_0001.MOV"].code == code
    assert found["IMG_0001.JPG"].state is OpState.SKIPPED
    assert found["IMG_0001.JPG"].code == PAIR_CODE
    assert found["IMG_0001.JPG"].message.startswith(
        "the other half of this Live Photo cannot be removed: "
    )
    assert found["IMG_0001.MOV"].message in found["IMG_0001.JPG"].message
    assert report.done == [] and report.bytes_freed == 0
    assert report.state is SessionState.FAILED
    assert world.snapshot() == before
    both_in_place(world)
    assert stored_files(world.root()) == []


def test_a_still_that_changed_keeps_both(world: World) -> None:
    plan = world.plan()
    world.write(B_STILL, still_bytes(9), mtime_ns=LATER)
    report = world.apply(plan)
    found = by_name(report)
    assert (found["IMG_0001.JPG"].state, found["IMG_0001.JPG"].code) == (
        OpState.SKIPPED,
        "changed",
    )
    assert (found["IMG_0001.MOV"].state, found["IMG_0001.MOV"].code) == (
        OpState.SKIPPED,
        PAIR_CODE,
    )
    both_in_place(world)
    assert stored_files(world.root()) == []


def test_files_outside_a_pair_go_on_when_a_pair_is_refused(world: World) -> None:
    world.write("A/other.jpg", b"same")
    world.write("B/other.jpg", b"same")
    world.index()
    world.keep_first("A/other.jpg", "B/other.jpg")
    plan = world.plan()
    world.write(B_MOTION, fake_movie(9), mtime_ns=LATER)
    report = world.apply(plan)
    assert [r.path.name for r in report.done] == ["other.jpg"]
    assert report.state is SessionState.PARTIAL
    both_in_place(world)


# --- a move that fails after the checks ---------------------------------------------


def refuse_the_movie(error: Exception) -> Callable[[RemovalRequest], None]:
    def hook(request: RemovalRequest) -> None:
        if request.planned.src.suffix == ".MOV":
            raise error

    return hook


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (ActionError("the disk said no"), OpState.FAILED),
        (SafetyError("the file to keep has changed", code="keeper_changed"), OpState.SKIPPED),
    ],
)
def test_a_failed_second_move_puts_the_first_half_back(
    world: World, error: Exception, state: OpState
) -> None:
    before = world.snapshot()
    world.backend.before_remove = refuse_the_movie(error)
    report = world.apply()

    found = by_name(report)
    assert found["IMG_0001.MOV"].state is state
    still = found["IMG_0001.JPG"]
    assert (still.state, still.code) == (OpState.SKIPPED, PAIR_CODE)
    assert still.message.startswith("put back: the other half of this Live Photo")
    assert str(error) in still.message
    assert report.done == [] and report.bytes_freed == 0
    assert report.state is SessionState.FAILED
    assert world.snapshot() == before
    both_in_place(world)
    assert stored_files(world.root()) == []
    assert remove_states(world, report.session_id) == {
        "IMG_0001.JPG": OpState.UNDONE,
        "IMG_0001.MOV": state,
    }
    [rollback] = undo_sessions(world)
    restores = world.operations(rollback)
    assert [(op.action, op.state) for op in restores] == [(OpAction.RESTORE, OpState.DONE)]
    assert OpLogRepo(world.db).get_session(report.session_id or 0).state is SessionState.FAILED


def test_a_misplaced_second_half_still_brings_the_first_back(world: World) -> None:
    def lose(request: RemovalRequest) -> None:
        if request.planned.src.suffix == ".MOV":
            raise fsops.MisplacedFile("could not move it back", request.planned.dst)

    world.backend.before_remove = lose
    report = world.apply()
    found = by_name(report)
    assert found["IMG_0001.MOV"].state is OpState.NEEDS_ATTENTION
    assert (found["IMG_0001.JPG"].state, found["IMG_0001.JPG"].code) == (
        OpState.SKIPPED,
        PAIR_CODE,
    )
    assert world.path(B_STILL).exists()


def test_a_half_that_cannot_be_put_back_needs_attention_and_says_where(world: World) -> None:
    before = world.snapshot()
    world.backend.before_remove = refuse_the_movie(ActionError("the disk said no"))

    def refuse_restore(request: RestoreRequest) -> None:
        raise ActionError("the quarantine is locked")

    world.backend.before_restore = refuse_restore
    report = world.apply()

    still = by_name(report)["IMG_0001.JPG"]
    assert still.state is OpState.NEEDS_ATTENTION and still.code == PAIR_CODE
    assert still.stored is not None and still.stored.exists()
    assert "the quarantine is locked" in still.message
    assert str(still.stored) in still.message
    assert report.bytes_freed > 0
    assert remove_states(world, report.session_id)["IMG_0001.JPG"] is OpState.DONE

    # The removal is still an ordinary logged one: undo brings it back later.
    world.backend.before_remove = world.backend.before_restore = None
    world.undo(report.session_id)
    assert world.snapshot() == before


# --- crashes ------------------------------------------------------------------------


@pytest.mark.parametrize("point", sorted(REMOVE_CRASHES))
def test_a_crash_while_moving_the_second_half_is_recovered_and_undoable(
    world: World, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    before = world.snapshot()
    hook, _ = REMOVE_CRASHES[point]
    hook(world, monkeypatch)
    with pytest.raises(Crash):
        world.apply()
    monkeypatch.undo()
    world.backend.before_remove = world.backend.after_remove = None
    world.reopen()

    recover(world.db)
    assert recover(world.db).settled == ()
    world.undo()
    assert world.snapshot() == before
    assert stored_files(world.root()) == []
    both_in_place(world)


def test_a_crash_while_putting_the_first_half_back_is_recovered(world: World) -> None:
    before = world.snapshot()
    world.backend.before_remove = refuse_the_movie(ActionError("the disk said no"))

    def crash(*_: object) -> None:
        raise Crash

    world.backend.after_restore = crash
    with pytest.raises(Crash):
        world.apply()
    world.backend.before_remove = world.backend.after_restore = None
    world.reopen()

    report = recover(world.db)
    assert [(s.action, s.state) for s in report.settled] == [(OpAction.RESTORE, OpState.DONE)]
    assert world.snapshot() == before
    both_in_place(world)
