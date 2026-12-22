"""Crash injection at every step of fixing tags and of undoing it, then recovery, then undo.

A crash is a BaseException raised from a hooked point; the library is closed and opened again
before recovery, as after a restart. Each crash hits the second of three files, so the first is
done and the third never reached. Whatever the step, one good file must be in every place.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from hashlib import sha256
from pathlib import Path

import pytest

from mediasift.actions import fsops, retag
from mediasift.actions import undo as undo_module
from mediasift.actions.oplog import WHERE, OperationLog
from mediasift.actions.recovery import RecoveryReport
from mediasift.core import ffmpeg
from mediasift.core.types import FileStatus
from mediasift.db.oplog import OpAction, OpLogRepo, OpState, SessionState
from mediasift.db.roots import RootsRepo
from tests.actions.move_kit import Files
from tests.actions.retag_kit import SongWorld, remember_answers
from tests.actions.test_move_recovery import patch
from tests.actions.test_plan_world import Crash
from tests.media.ffmpeg_util import requires_ffmpeg

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]

RELS = ["a.mp3", "b.mp3", "c.mp3"]
Patcher = pytest.MonkeyPatch
Hook = Callable[[Patcher], None]


@pytest.fixture
def world(tmp_path: Path, songs: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SongWorld]:
    remember_answers(monkeypatch)
    made = SongWorld(tmp_path, songs)
    for rel, source in zip(RELS, ("song.mp3", "other.mp3", "plain-song.mp3"), strict=True):
        made.put(rel, source)
    made.scan()
    yield made
    made.close()


def fix_all(world: SongWorld) -> None:
    world.retag(*(world.edit(rel, artist="New", title=f"Title of {rel}") for rel in RELS))


def crash(world: SongWorld, hook: Hook, action: Callable[[], object]) -> None:
    with pytest.MonkeyPatch.context() as monkeypatch:
        hook(monkeypatch)
        with pytest.raises(Crash):
            action()
    world.reopen()


def write_half_then_crash(monkeypatch: Patcher) -> None:
    calls: list[int] = []
    real = retag._write_copy

    def hooked(path: Path, output: Path, *args: object, **kwargs: object) -> None:
        calls.append(1)
        if len(calls) == 2:
            output.write_bytes(path.read_bytes()[:3000])
            raise Crash
        real(path, output, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(retag, "_write_copy", hooked)


def at(owner: object, name: str, *, call: int = 2, after: bool = False) -> Hook:
    return lambda monkeypatch: patch(monkeypatch, owner, name, call=call, after=after)


BEFORE_LOGGING: dict[str, Hook] = {
    "before the copy is created": at(retag, "_create_empty"),
    "before the copy is written": at(retag, "_write_copy"),
    "during the copy": write_half_then_crash,
    "before verifying": at(retag, "_write_copy", after=True),
    "after verifying": at(retag, "_expect_faithful", after=True),
    "before pending": at(OperationLog, "log_pending"),
}
AFTER_LOGGING: dict[str, tuple[Hook, OpState, bool]] = {
    # hook, how recovery settles the operation, whether the second file has its new tags
    "after pending": (at(OperationLog, "log_pending", after=True), OpState.FAILED, False),
    "between the moves": (
        at(fsops, "move_no_replace", call=3, after=True),
        OpState.FAILED,
        False,
    ),
    "after the moves": (at(retag, "carry_out", after=True), OpState.DONE, True),
    "before done": (at(OperationLog, "settle"), OpState.DONE, True),
    "in the transaction of done": (at(retag, "index_new_content"), OpState.DONE, True),
}


def expect_consistent(world: SongWorld, before: Files, tagged: set[str]) -> None:
    """One good file in every place: the original, or the one with the new tags."""
    for rel in RELS:
        data = world.path(rel).read_bytes()
        if rel in tagged:
            assert world.tags(rel)["title"] == f"Title of {rel}"
            assert before[rel][0] in [sha256(old).hexdigest() for old in world.quarantined()]
        else:
            assert sha256(data).hexdigest() == before[rel][0]
        assert world.record(rel).status is FileStatus.PRESENT
    assert set(world.files()) == set(before)
    world.nothing_left_over()
    scan = world.scan()
    assert (scan.new, scan.missing, scan.changed) == (0, 0, 0)


def undo_everything(world: SongWorld, before: Files) -> None:
    if world.quarantined():
        world.undo()
    assert world.files() == before


@pytest.mark.parametrize("step", BEFORE_LOGGING)
def test_a_crash_before_anything_was_logged(world: SongWorld, step: str) -> None:
    before = world.files()
    crash(world, BEFORE_LOGGING[step], lambda: fix_all(world))
    report = world.recover()
    assert report.settled == () and report.problems == ()
    [session] = OpLogRepo(world.db).list_sessions()
    assert session.state is SessionState.PARTIAL
    expect_consistent(world, before, {"a.mp3"})
    undo_everything(world, before)


@pytest.mark.parametrize("step", AFTER_LOGGING)
def test_a_crash_after_the_operation_was_logged(world: SongWorld, step: str) -> None:
    before = world.files()
    hook, state, second_done = AFTER_LOGGING[step]
    crash(world, hook, lambda: fix_all(world))
    report = world.recover()
    assert [settled.state for settled in report.settled] == [state]
    expect_consistent(world, before, {"a.mp3", "b.mp3"} if second_done else {"a.mp3"})
    if second_done:
        stored = world.metadata("b.mp3")
        assert stored is not None and stored.artist == "New"
        assert world.full_hash("b.mp3") is not None
    assert world.recover().settled == ()  # nothing is settled twice
    undo_everything(world, before)


UNDO_STEPS: dict[str, tuple[Hook, OpState]] = {
    "before pending": (at(OperationLog, "log_pending"), OpState.PENDING),
    "after pending": (at(OperationLog, "log_pending", after=True), OpState.FAILED),
    "between the moves": (at(fsops, "move_no_replace", call=3, after=True), OpState.FAILED),
    "after the moves": (at(undo_module, "carry_out", after=True), OpState.DONE),
    "before done": (at(OperationLog, "settle"), OpState.DONE),
    "in the transaction of done": (at(undo_module, "index_new_content"), OpState.DONE),
}


@pytest.mark.parametrize("step", UNDO_STEPS)
def test_a_crash_while_undoing(world: SongWorld, step: str) -> None:
    before = world.files()
    fix_all(world)
    hook, state = UNDO_STEPS[step]
    crash(world, hook, lambda: world.undo())
    report = world.recover()
    expected = [] if state is OpState.PENDING else [state]
    assert [settled.state for settled in report.settled] == expected
    done = {"c.mp3", "b.mp3"} if state is OpState.DONE else {"c.mp3"}
    for rel in RELS:  # one good file in every place
        assert (world.files()[rel] == before[rel]) == (rel in done)
    world.nothing_left_over()
    world.undo()
    assert world.files() == before
    scan = world.scan()
    assert (scan.new, scan.missing, scan.changed) == (0, 0, 0)


def between_the_moves(world: SongWorld) -> None:
    crash(world, at(fsops, "move_no_replace", call=3, after=True), lambda: fix_all(world))
    assert not world.path("b.mp3").exists()


def attention(world: SongWorld, report: RecoveryReport) -> Path:
    """The one operation needs a person, and says where the file is."""
    [settled] = report.settled
    assert settled.state is OpState.NEEDS_ATTENTION
    [op] = [
        op
        for op in OpLogRepo(world.db).operations(OpLogRepo(world.db).list_sessions()[0].id)
        if op.state is OpState.NEEDS_ATTENTION
    ]
    assert op.action is OpAction.RETAG and op.error
    return Path(op.detail[WHERE])


def test_recovery_never_replaces_a_file_that_came_meanwhile(world: SongWorld) -> None:
    before = world.files()
    between_the_moves(world)
    world.path("b.mp3").write_bytes(b"a new download")
    where = attention(world, world.recover())
    assert sha256(where.read_bytes()).hexdigest() == before["b.mp3"][0]
    assert world.path("b.mp3").read_bytes() == b"a new download"


def test_recovery_does_not_touch_a_read_only_folder(world: SongWorld) -> None:
    before = world.files()
    between_the_moves(world)
    RootsRepo(world.db).set_read_only(world.root().id, True)
    where = attention(world, world.recover())
    assert (
        sha256(where.read_bytes()).hexdigest() == before["b.mp3"][0]
        and not world.path("b.mp3").exists()
    )


def test_recovery_reports_an_original_that_is_gone(world: SongWorld) -> None:
    between_the_moves(world)
    [stored] = world.path(".mediasift-quarantine").rglob("b.mp3")
    stored.unlink()
    where = attention(world, world.recover())
    assert where.exists()  # the copy with the new tags, the last one there is


def test_a_crash_in_recovery_is_recovered_from(world: SongWorld) -> None:
    before = world.files()
    between_the_moves(world)
    crash(world, at(fsops, "move_no_replace", call=1, after=True), world.recover)
    report = world.recover()
    assert [settled.state for settled in report.settled] == [OpState.FAILED]
    expect_consistent(world, before, {"a.mp3"})
    undo_everything(world, before)


def test_only_a_temporary_copy_of_our_own_is_removed(world: SongWorld) -> None:
    """The name in the session comes from the database; anything else it names is kept."""
    crash(world, BEFORE_LOGGING["before the copy is created"], lambda: fix_all(world))
    repo = OpLogRepo(world.db)
    [session] = repo.list_sessions()
    victim = world.path("c.mp3")
    repo.set_session_state(session.id, SessionState.RUNNING, summary={retag.MAKING: str(victim)})
    report = world.recover()
    assert victim.exists() and len(report.problems) == 1


def test_recovery_works_without_ffmpeg(world: SongWorld) -> None:
    before = world.files()
    crash(world, AFTER_LOGGING["before done"][0], lambda: fix_all(world))
    ffmpeg.configure(ffmpeg=str(world.folder / "no"), ffprobe=str(world.folder / "no"))
    try:
        assert [settled.state for settled in world.recover().settled] == [OpState.DONE]
    finally:
        ffmpeg.configure()
    assert world.metadata("b.mp3") is None
    expect_consistent(world, before, {"a.mp3", "b.mp3"})
