"""A library on disk for the planner, executor, undo and recovery tests, and its own tests.

Files are written below tmp_path, indexed by the real scanner and grouped by the real exact
matcher, so the tests act on what MediaSift itself recorded.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from mediasift.actions.backends import BACKENDS, QuarantineBackend, RemovalBackend
from mediasift.actions.backends.base import RemovalRequest, RestoredFile, RestoreRequest, StoredFile
from mediasift.actions.executor import ExecutionReport, execute
from mediasift.actions.plan import ActionPlan, build_plan
from mediasift.actions.undo import UndoReport, undo
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.core.types import Choice, DecisionSource, FileRecord, MatchKind, Root
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.oplog import Operation, OpLogRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.match.exact import ExactMatcher
from mediasift.scan.scanner import Scanner, ScanResult

# name -> (content, modified time)
Snapshot = dict[str, tuple[bytes, int] | None]

MTIME = 1_600_000_000 * 10**9


class Crash(BaseException):
    """A simulated crash: nothing in MediaSift may catch it."""


class Hooked(QuarantineBackend):
    """The quarantine, with places to hook into right before and after it moves a file."""

    def __init__(self) -> None:
        super().__init__()
        self.before_remove: Callable[[RemovalRequest], None] | None = None
        self.after_remove: Callable[[StoredFile], None] | None = None
        self.before_restore: Callable[[RestoreRequest], None] | None = None
        self.after_restore: Callable[[RestoredFile], None] | None = None

    def remove(self, request: RemovalRequest) -> StoredFile:
        if self.before_remove is not None:
            self.before_remove(request)
        stored = super().remove(request)
        if self.after_remove is not None:
            self.after_remove(stored)
        return stored

    def restore(self, request: RestoreRequest) -> RestoredFile:
        if self.before_restore is not None:
            self.before_restore(request)
        restored = super().restore(request)
        if self.after_restore is not None:
            self.after_restore(restored)
        return restored


class World:
    """One library and its folders below a test's own folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.db = Database.open(folder / "library")
        self.roots: dict[str, Root] = {}
        self.backend = Hooked()
        self.others: dict[str, RemovalBackend] = {}

    # --- disk ---

    def root(self, name: str = "photos") -> Root:
        if name not in self.roots:
            (self.folder / name).mkdir(parents=True, exist_ok=True)
            self.roots[name] = RootsRepo(self.db).add(self.folder / name)
        return self.roots[name]

    def path(self, rel: str, root: str = "photos") -> Path:
        return self.root(root).path / rel

    def write(
        self, rel: str, data: bytes = b"photo", root: str = "photos", mtime_ns: int = MTIME
    ) -> Path:
        path = self.path(rel, root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, ns=(mtime_ns, mtime_ns))
        return path

    def snapshot(self, root: str = "photos") -> Snapshot:
        """Folders and files below a root, without the quarantine."""
        return snapshot(self.root(root).path)

    # --- index ---

    def scan(self) -> ScanResult:
        return Scanner(self.db).scan()

    def match(self) -> None:
        ExactMatcher(self.db).run(JobContext())

    def index(self) -> None:
        self.scan()
        self.match()

    def record(self, rel: str, root: str = "photos") -> FileRecord:
        found = FilesRepo(self.db).find_by_paths(self.root(root).id, [rel])
        return found[str(Path(rel))]

    def decide(self, choices: Mapping[str, Choice], root: str = "photos") -> None:
        """The user's decision for each file, in every group it is in."""
        matches = MatchesRepo(self.db)
        decisions = []
        for rel, choice in choices.items():
            file_id = self.record(rel, root).id
            for group_id in matches.groups_of_file(file_id):
                decisions.append(Decision(group_id, file_id, choice, DecisionSource.USER))
        matches.set_decisions(decisions)

    def keep_first(self, *rels: str) -> None:
        """Keep the first file, remove the others."""
        self.decide({rel: Choice.KEEP if i == 0 else Choice.REMOVE for i, rel in enumerate(rels)})

    # --- actions ---

    def backends(self, name: str) -> RemovalBackend:
        if name == "quarantine":
            return self.backend
        return self.others[name] if name in self.others else BACKENDS.get(name)

    def plan(self, **options: Any) -> ActionPlan:
        options.setdefault("backend_name", "quarantine")
        return build_plan(self.db, backends=self.backends, **options)

    def apply(
        self, plan: ActionPlan | None = None, job: JobContext | None = None
    ) -> ExecutionReport:
        return execute(self.db, plan or self.plan(), job, backends=self.backends)

    def undo(self, session_id: int | None = None, job: JobContext | None = None) -> UndoReport:
        return undo(self.db, session_id, job, backends=self.backends)

    def operations(self, session_id: int) -> list[Operation]:
        return OpLogRepo(self.db).operations(session_id)

    def count_rows(self, table: str) -> int:
        return int(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def reopen(self) -> None:
        """Close and open the library, as after a restart."""
        self.db.close()
        self.db = Database.open(self.folder / "library")

    def close(self) -> None:
        self.db.close()


def snapshot(top: Path) -> Snapshot:
    """Names, contents and modified times below a folder, quarantine left out."""
    found: Snapshot = {}
    for folder, dirs, names in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d != QUARANTINE_FOLDER)
        rel_folder = Path(folder).relative_to(top)
        for name in dirs:
            found[(rel_folder / name).as_posix() + "/"] = None
        for name in names:
            path = Path(folder) / name
            found[(rel_folder / name).as_posix()] = (path.read_bytes(), path.stat().st_mtime_ns)
    return found


def stored_files(root: Root) -> list[Path]:
    """Files in the quarantine of a root, manifests left out."""
    quarantine = root.path / QUARANTINE_FOLDER
    if not quarantine.exists():
        return []
    return sorted(p for p in quarantine.rglob("*") if p.is_file() and p.name != "manifest.jsonl")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


# --- the kit itself -----------------------------------------------------------------


def test_snapshot_sees_names_contents_and_times(world: World) -> None:
    world.write("a/one.jpg", b"1")
    before = world.snapshot()
    world.write("a/one.jpg", b"1", mtime_ns=MTIME + 10**9)
    assert world.snapshot() != before
    assert set(before) == {"a/", "a/one.jpg"}


def test_index_groups_copies(world: World) -> None:
    world.write("a.jpg", b"same")
    world.write("b.jpg", b"same")
    world.write("c.jpg", b"other")
    world.index()
    groups = list(MatchesRepo(world.db).iter_groups(MatchKind.EXACT))
    assert len(groups) == 1
    assert {m.file_id for m in groups[0].members} == {
        world.record("a.jpg").id,
        world.record("b.jpg").id,
    }
