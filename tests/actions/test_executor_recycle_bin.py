"""Apply, undo and recovery through the Recycle Bin backend, with a fake shell and bin.

The bin lives in tmp_path (see ``test_recycle_bin``); the real one is never used here.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.actions.backends.base import StoredFile
from mediasift.actions.backends.recycle_bin import RecycleBinBackend
from mediasift.actions.manifest import read_manifest
from mediasift.actions.recovery import recover
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.db.oplog import OpState, SessionState
from tests.actions.test_plan_world import Crash, World, stored_files
from tests.actions.test_recycle_bin import FakeBin

RELS = ["keep.jpg", "dir/copy1.jpg", "dir/copy2.jpg"]


class CrashingBin(RecycleBinBackend):
    """Crashes right after the file arrived in the bin, before the log hears of it."""

    def __init__(self, fake: FakeBin) -> None:
        super().__init__(send=fake.send, volume=fake.info, delay=0)
        self.crash = False

    def remove(self, request: object) -> StoredFile:
        stored = super().remove(request)  # type: ignore[arg-type]
        if self.crash:
            raise Crash
        return stored


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


@pytest.fixture
def fake(world: World) -> FakeBin:
    return FakeBin(world.folder)  # the volume is the test's folder, the root inside it


@pytest.fixture
def bin_backend(world: World, fake: FakeBin) -> CrashingBin:
    backend = CrashingBin(fake)
    world.others["recycle_bin"] = backend
    return backend


def prepared(world: World) -> dict[str, tuple[bytes, int] | None]:
    for rel in RELS:
        world.write(rel, b"same content")
    world.index()
    world.keep_first(*RELS)
    return world.snapshot()


def test_undo_from_the_recycle_bin_restores_the_tree(
    world: World, fake: FakeBin, bin_backend: CrashingBin
) -> None:
    before = prepared(world)
    report = world.apply(world.plan(backend_name="recycle_bin"))
    assert report.state is SessionState.DONE and len(report.done) == 2
    assert len(fake.contents()) == 2
    assert stored_files(world.root()) == []  # guards released
    for result in report.done:
        assert result.stored is not None and result.stored.parent == fake.folder
    [manifest] = (world.root().path / QUARANTINE_FOLDER).rglob("manifest.jsonl")
    assert [e.event for e in read_manifest(manifest)] == ["pending", "done"] * 2

    undone = world.undo()
    assert len(undone.restored) == 2
    assert world.snapshot() == before
    assert fake.contents() == []


def test_a_bin_that_deletes_for_good_leaves_the_file_in_place(
    world: World, fake: FakeBin, bin_backend: CrashingBin
) -> None:
    before = prepared(world)
    fake.mode = "nuke"
    report = world.apply(world.plan(backend_name="recycle_bin"))
    assert [r.state for r in report.results] == [OpState.FAILED, OpState.FAILED]
    assert world.snapshot() == before


def test_crash_after_the_bin_took_the_file_is_recovered_and_undone(
    world: World, fake: FakeBin, bin_backend: CrashingBin
) -> None:
    before = prepared(world)
    bin_backend.crash = True
    with pytest.raises(Crash):
        world.apply(world.plan(backend_name="recycle_bin"))
    bin_backend.crash = False
    world.reopen()
    report = recover(world.db, backends=world.backends)
    assert [s.state for s in report.settled] == [OpState.DONE]
    world.undo()
    assert world.snapshot() == before
    assert fake.contents() == []
