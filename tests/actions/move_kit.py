"""A library on disk for the organize tests: plan, move, undo and recover, with hooks.

Files are written below tmp_path and indexed by the real scanner. The target folder lies in
the ``photos`` root. The other volume is simulated by ``copy=True``, which makes the mover
believe that no file can be renamed into its destination folder: CI machines have one disk,
and every step of the copy path (temporary copy, verification, rename into place, original to
the quarantine) is the same code whether or not the volumes really differ.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from mediasift.actions import fsops
from mediasift.actions.move import MoveItem, MoveReport, move_files
from mediasift.actions.recovery import RecoveryReport, recover
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import Operation, OpLogRepo
from mediasift.jobs.context import JobContext
from mediasift.organize.plan import OrganizePlan, organize_plan
from tests.actions.test_plan_world import World

TEMPLATE = "{year}/{name}{ext}"
LATEST = datetime(2026, 1, 1)

# relative path -> (sha256, modified time); folders are left out, since organizing may leave
# empty ones behind after an undo.
Files = dict[str, tuple[str, int]]


def files_below(top: Path, *, quarantine: bool = False) -> Files:
    """Every file below ``top`` with its content hash and modified time."""
    found: Files = {}
    for folder, dirs, names in os.walk(top):
        if not quarantine:
            dirs[:] = [d for d in dirs if d != QUARANTINE_FOLDER]
        for name in names:
            path = Path(folder) / name
            rel = path.relative_to(top).as_posix()
            found[rel] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    return found


def everything_below(top: Path) -> list[tuple[str, int, int]]:
    """Folders and files with their sizes and times, the quarantine included: for dry runs."""
    found = []
    for folder, dirs, names in os.walk(top):
        dirs.sort()
        for name in sorted(dirs + names):
            st = (Path(folder) / name).lstat()
            found.append(((Path(folder) / name).as_posix(), st.st_size, st.st_mtime_ns))
    return found


def temp_copies(top: Path) -> list[Path]:
    return sorted(top.rglob(".mediasift-copy-*"))


class MoveWorld(World):
    """``World`` with an organize target and the mover."""

    def target(self) -> Path:
        return self.path("sorted")

    def organize_plan(self, template: str = TEMPLATE, **options: Any) -> OrganizePlan:
        options.setdefault("not_after", LATEST)
        return organize_plan(self.db, options.pop("target", self.target()), template, **options)

    def items(self, plan: OrganizePlan) -> list[MoveItem]:
        return [MoveItem(p.file, p.destination, plan.target_root.id) for p in plan.moves]

    def organize(
        self,
        plan: OrganizePlan | None = None,
        job: JobContext | None = None,
        *,
        copy: bool = False,
    ) -> MoveReport:
        chosen = plan or self.organize_plan()
        return move_files(
            self.db,
            self.items(chosen),
            job,
            same_volume=(lambda *_: False) if copy else fsops.on_same_volume,
            quarantine=self.backend,
        )

    def recover(self) -> RecoveryReport:
        return recover(self.db, backends=self.backends)

    def files(self, root: str = "photos") -> Files:
        return files_below(self.root(root).path)

    def ids(self, root: str = "photos") -> dict[str, int]:
        """Index rows of a root by relative path, present ones only."""
        return {
            record.rel_path.as_posix(): record.id
            for record in FilesRepo(self.db).iter_root(self.root(root).id)
            if record.status.value == "present"
        }

    def all_operations(self) -> list[Operation]:
        repo = OpLogRepo(self.db)
        return [
            op for session in reversed(repo.list_sessions()) for op in repo.operations(session.id)
        ]
