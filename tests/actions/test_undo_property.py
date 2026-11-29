"""Property: apply then undo is the identity, for random small trees and random decisions.

The tree is compared by folder names, file names, contents and modified times; the quarantine
folder stays behind with its manifest, as history, and is left out of the comparison.
"""

from __future__ import annotations

import itertools
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mediasift.core.types import Choice, DecisionSource, FileRecord, FileStatus, MatchKind
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from tests.actions.test_plan_world import MTIME, World, stored_files

_COUNTER = itertools.count()

folders = st.sampled_from(["", "a/", "a/b/", "c/", "صور/"])
names = st.text(st.sampled_from("abcxyz01é"), min_size=1, max_size=6)
files = st.lists(
    st.tuples(
        folders,
        names,
        st.integers(0, 2),  # content: few values, so copies are common
        st.integers(0, 10**6),  # seconds added to the modified time
    ),
    min_size=2,
    max_size=8,
    unique_by=lambda f: f[0] + f[1],
)
choices = st.sampled_from([Choice.KEEP, Choice.REMOVE, Choice.REMOVE, Choice.UNDECIDED])


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(tree=files, data=st.data())
def test_undo_after_apply_is_the_identity(
    tmp_path: Path,
    tree: list[tuple[str, str, int, int]],
    data: st.DataObject,
) -> None:
    world = World(tmp_path / f"case{next(_COUNTER)}")
    try:
        for folder, name, content, seconds in tree:
            world.write(f"{folder}{name}.jpg", b"content %d" % content, mtime_ns=MTIME + seconds)
        world.index()
        ids = {rel: record.id for rel, record in _records(world).items()}
        matches = MatchesRepo(world.db)
        decisions = [
            Decision(group.id, member.file_id, data.draw(choices), DecisionSource.USER)
            for group in matches.iter_groups(MatchKind.EXACT)
            for member in group.members
        ]
        matches.set_decisions(decisions)
        before = world.snapshot()

        plan = world.plan()
        report = world.apply(plan)
        assert len(report.done) == len(plan.items)
        for result in report.done:
            assert not result.path.exists()
        if report.done:
            undone = world.undo()
            assert len(undone.restored) == len(report.done)

        assert world.snapshot() == before
        assert stored_files(world.root()) == []
        scan = world.scan()
        assert (scan.new, scan.missing, scan.changed) == (0, 0, 0)
        after = _records(world)
        assert {rel: record.id for rel, record in after.items()} == ids
        assert all(record.status is FileStatus.PRESENT for record in after.values())
    finally:
        world.close()


def _records(world: World) -> dict[str, FileRecord]:
    return {
        record.rel_path.as_posix(): record
        for record in FilesRepo(world.db).iter_root(world.root().id)
    }
