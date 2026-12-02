"""A library and a card on disk for the import tests: plan, import, undo and recover.

The card is a folder beside the library's roots, never one of them, as a memory card or a
phone mounted as a drive would be. Its files are written below tmp_path with a fixed modified
time, so the template ``{year}/{name}{ext}`` puts them in ``sorted/2020``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mediasift.actions.importing import ImportItem, ImportReport, import_files
from mediasift.jobs.context import JobContext
from mediasift.organize.importing import ImportPlan, import_plan
from tests.actions.move_kit import LATEST, TEMPLATE, MoveWorld, files_below
from tests.actions.test_plan_world import MTIME, Snapshot, snapshot

CARD = "card"


class ImportWorld(MoveWorld):
    """``MoveWorld`` with a card to import from. The target is ``photos/sorted``."""

    def card(self, rel: str = "") -> Path:
        return self.folder / CARD / rel if rel else self.folder / CARD

    def put(self, rel: str, data: bytes = b"photo", mtime_ns: int = MTIME) -> Path:
        """A file on the card."""
        path = self.card(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, ns=(mtime_ns, mtime_ns))
        return path

    def card_snapshot(self) -> Snapshot:
        return snapshot(self.card())

    def import_plan(self, template: str = TEMPLATE, **options: Any) -> ImportPlan:
        self.root()  # the target's root exists before anything is planned
        options.setdefault("not_after", LATEST)
        source = options.pop("source", self.card())
        target = options.pop("target", self.target())
        return import_plan(self.db, source, target, template, **options)

    def run_import(
        self, plan: ImportPlan | None = None, job: JobContext | None = None
    ) -> ImportReport:
        chosen = plan or self.import_plan()
        return import_files(self.db, items_of(chosen), job, source=chosen.source)

    def target_files(self) -> dict[str, tuple[str, int]]:
        return files_below(self.target()) if self.target().exists() else {}


def items_of(plan: ImportPlan) -> list[ImportItem]:
    """What ``api.Library.import_files`` hands to the runner."""
    return [
        ImportItem(
            planned.file.path,
            planned.destination,
            plan.target_root.id,
            planned.file.signature,
            planned.file.full_hash,
        )
        for planned in plan.files
    ]
