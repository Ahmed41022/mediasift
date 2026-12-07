"""Carry out a plan, one file at a time, logging each step before it happens.

For every item:

1. ``checks.check_item``: the file and a keeper are re-verified on disk, content re-hashed;
2. the session's manifest in that root is created if needed, the destination is planned;
3. ``pending`` is committed to the log and synced to the manifest;
4. the backend moves the file;
5. the outcome is committed, with the index row marked missing in the same transaction.

A refusal of a check skips the item with its code; nothing moved. A failure of the system
fails it; nothing moved. ``MisplacedFile`` (a file that could not be put back) needs a
person's attention and names the place. Cancelling stops between items: what was done stays
logged and can be undone. Anything else, a crash included, leaves ``pending`` rows and a
``running`` session behind, which ``recovery.recover`` settles on the next start.

Single-threaded on purpose: safety over speed.

**Live Photos.** A still and the motion part planned with it (``PlanItem.goes_with``) are one
unit. Every item of a unit is checked before any of them moves; when one fails, all of them
are skipped (code ``pair_incomplete`` for the others, saying why). Should a move then fail
after another half moved (a race after the checks), the halves already moved are taken back
at once by an undo session of their own (``undo.undo_operations``), logged like any undo; a
half that cannot be taken back needs attention, and says where it is and why. Each half stays
an ordinary logged removal, so recovery and undo treat it as before. A cancel during the
checks leaves the whole unit alone; once its moves have started, the unit is finished first.

The removed file's index row is marked ``missing`` and kept, with its id, features and
decisions: undo makes it ``present`` again, and a rescan of a restored file finds it unchanged.
Matching leaves missing files out, so the next run drops it from its groups.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.actions import checks, fsops, manifest
from mediasift.actions.backends import BACKENDS, RemovalBackend
from mediasift.actions.backends.base import PlannedRemoval, RemovalRequest, StoredFile
from mediasift.actions.checks import CheckedItem
from mediasift.actions.oplog import (
    CODE,
    GROUP_ID,
    MANIFEST,
    PLANNED,
    ROOT_ID,
    SESSION,
    STORED,
    WHERE,
    OperationLog,
    new_folder_name,
)
from mediasift.actions.plan import ActionPlan, BackendFactory, PlanItem
from mediasift.actions.undo import undo_operations
from mediasift.core.errors import ActionError, JobCancelled, LibraryError, SafetyError
from mediasift.core.paths import display_path
from mediasift.core.types import FileStatus, Root
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.oplog import NewOperation, OpAction, OpState, SessionKind, SessionState
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

STAGE = "removing"


@dataclass(frozen=True, slots=True)
class ItemResult:
    """What happened to one item. ``code`` is the refusal's code for skipped items."""

    file_id: int
    path: Path
    state: OpState
    operation_id: int | None = None
    stored: Path | None = None
    code: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """The outcome of a session. ``session_id`` is None when the plan was empty."""

    session_id: int | None
    state: SessionState
    results: tuple[ItemResult, ...] = ()
    bytes_freed: int = 0
    problems: tuple[str, ...] = field(default_factory=tuple)

    def with_state(self, state: OpState) -> list[ItemResult]:
        return [result for result in self.results if result.state is state]

    @property
    def done(self) -> list[ItemResult]:
        return self.with_state(OpState.DONE)

    @property
    def skipped(self) -> list[ItemResult]:
        return self.with_state(OpState.SKIPPED)

    @property
    def failed(self) -> list[ItemResult]:
        return self.with_state(OpState.FAILED)

    @property
    def needs_attention(self) -> list[ItemResult]:
        return self.with_state(OpState.NEEDS_ATTENTION)


def execute(
    db: Database,
    plan: ActionPlan,
    job: JobContext | None = None,
    *,
    backends: BackendFactory = BACKENDS.get,
) -> ExecutionReport:
    """Remove the files of a plan. Refuses a library opened for reading."""
    if not db.writable:
        raise LibraryError("the library is open for reading only; nothing was removed")
    job = job or JobContext()
    if not plan.items:
        return ExecutionReport(None, SessionState.DONE)
    run = _Run(db, plan, job, backends(plan.backend), backends)
    return run.execute()


PAIR_CODE = "pair_incomplete"


def units(items: Sequence[PlanItem]) -> list[list[PlanItem]]:
    """Items that go together, in plan order: a still with its motion part, else one item."""
    found: dict[int, list[PlanItem]] = {}
    for item in items:
        key = item.goes_with if item.goes_with is not None else item.file.id
        found.setdefault(key, []).append(item)
    return list(found.values())


class _Run:
    def __init__(
        self,
        db: Database,
        plan: ActionPlan,
        job: JobContext,
        backend: RemovalBackend,
        backends: BackendFactory,
    ) -> None:
        self._db = db
        self._plan = plan
        self._job = job
        self._backend = backend
        self._backends = backends
        self._log = OperationLog(db)
        self._files = FilesRepo(db)
        self._roots = {root.id: root for root in RootsRepo(db).list()}
        self._manifests: dict[int, Path] = {}
        self._results: list[ItemResult] = []
        self._freed = 0
        session = self._log.repo.create_session(
            SessionKind.REMOVE,
            summary={"backend": plan.backend, "kind": plan.kind.value, "items": len(plan.items)},
        )
        self._session_id = session.id
        self._folder = new_folder_name(session.id)
        self._log.repo.set_session_state(
            session.id, SessionState.RUNNING, summary={"folder": self._folder}
        )

    def execute(self) -> ExecutionReport:
        cancelled = False
        with self._job.stage(STAGE, len(self._plan.items)) as stage:
            for unit in units(self._plan.items):
                if self._job.cancelled:
                    cancelled = True
                    break
                try:
                    self._unit(unit)
                except JobCancelled:
                    cancelled = True
                    break
                for item in unit:
                    stage.advance(current=display_path(item.file.path))
        state = self._final_state(cancelled)
        counts = {s.value: len([r for r in self._results if r.state is s]) for s in OpState}
        self._log.repo.set_session_state(
            self._session_id, state, summary={"counts": counts, "bytes_freed": self._freed}
        )
        return ExecutionReport(
            self._session_id,
            state,
            tuple(self._results),
            self._freed,
            tuple(self._log.problems),
        )

    def _final_state(self, cancelled: bool) -> SessionState:
        if cancelled:
            return SessionState.CANCELLED
        states = {result.state for result in self._results}
        if states <= {OpState.DONE}:
            return SessionState.DONE
        if OpState.DONE in states:
            return SessionState.PARTIAL
        return SessionState.FAILED

    # --- units of items ---

    def _unit(self, unit: list[PlanItem]) -> None:
        """Check every item, then move them one by one; a unit of one is a plain item."""
        prepared: list[tuple[PlanItem, CheckedItem, PlannedRemoval]] = []
        for item in unit:
            refusal = self._try_prepare(item)
            if isinstance(refusal, ItemResult):
                for other in unit:
                    if other is not item:
                        why = _other_half(refusal.message)
                        self._refused(other, OpState.SKIPPED, PAIR_CODE, why)
                return
            prepared.append((item, *refusal))
        moved: list[tuple[PlanItem, int]] = []
        for item, checked, planned in prepared:
            result = self._one(item, checked, planned)
            if result.state is OpState.DONE and result.operation_id is not None:
                moved.append((item, result.operation_id))
                continue
            if len(unit) > 1:
                self._stop_unit(unit, item, result, moved)
            return

    def _try_prepare(self, item: PlanItem) -> tuple[CheckedItem, PlannedRemoval] | ItemResult:
        """The checked item, or the refusal that was logged for it."""
        try:
            return self._prepare(item)
        except SafetyError as exc:
            return self._refused(item, OpState.SKIPPED, exc.code, str(exc))
        except ActionError as exc:
            return self._refused(item, OpState.FAILED, None, str(exc))

    def _stop_unit(
        self,
        unit: list[PlanItem],
        failed: PlanItem,
        result: ItemResult,
        moved: list[tuple[PlanItem, int]],
    ) -> None:
        """An item of a unit did not move: the rest stays, and what moved comes back."""
        why = result.message or result.code or result.state.value
        reached = {item.file.id for item, _ in moved} | {failed.file.id}
        for item in unit:
            if item.file.id not in reached:
                self._refused(item, OpState.SKIPPED, PAIR_CODE, _other_half(why))
        if moved:
            self._take_back(moved, why)

    def _take_back(self, moved: list[tuple[PlanItem, int]], why: str) -> None:
        """Undo the halves that moved, newest first, and say what became of each."""
        items = {op_id: item for item, op_id in moved}
        report = undo_operations(
            self._db,
            self._session_id,
            [op_id for _, op_id in reversed(moved)],
            backends=self._backends,
        )
        reason = _other_half(why)
        for undone in report.results:
            item = items[undone.removal_id]
            if undone.state is OpState.DONE and undone.restored is not None:
                self._freed -= item.frees
                where = (
                    f"; it came back as {display_path(undone.restored)}" if undone.renamed else ""
                )
                self._replace(
                    ItemResult(
                        item.file.id,
                        item.file.path,
                        OpState.SKIPPED,
                        undone.removal_id,
                        code=PAIR_CODE,
                        message=f"put back: {reason}{where}",
                    )
                )
            else:
                stored = self._stored_at(undone.removal_id)
                self._replace(
                    ItemResult(
                        item.file.id,
                        item.file.path,
                        OpState.NEEDS_ATTENTION,
                        undone.removal_id,
                        stored,
                        PAIR_CODE,
                        f"{reason}; this half could not be put back ({undone.message}), it is "
                        f"at {display_path(stored) if stored is not None else '?'}",
                    )
                )

    def _stored_at(self, op_id: int) -> Path | None:
        return self._log.repo.get_operation(op_id).dst

    def _replace(self, result: ItemResult) -> None:
        self._results = [
            result if (r.operation_id, r.file_id) == (result.operation_id, result.file_id) else r
            for r in self._results
        ]

    # --- one item ---

    def _one(self, item: PlanItem, checked: CheckedItem, planned: PlannedRemoval) -> ItemResult:
        """Log the checked item ahead, move it, and settle it. Returns what happened."""
        try:
            op = self._log.log_pending(
                self._session_id, self._new_operation(item, checked, planned)
            )
        except ActionError as exc:
            result = ItemResult(item.file.id, item.file.path, OpState.FAILED, message=str(exc))
            self._results.append(result)
            return result
        request = RemovalRequest(planned, checked.file.signature, checked.keeper)
        try:
            stored = self._backend.remove(request)
        except fsops.MisplacedFile as exc:
            settled = self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            return self._add(
                item, settled.id, OpState.NEEDS_ATTENTION, message=str(exc), stored=exc.path
            )
        except SafetyError as exc:
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            return self._add(item, op.id, OpState.SKIPPED, code=exc.code, message=str(exc))
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            return self._add(item, op.id, OpState.FAILED, message=str(exc))
        return self._done(item, op.id, stored)

    def _prepare(self, item: PlanItem) -> tuple[CheckedItem, PlannedRemoval]:
        """Check as late as possible, then plan where the file goes."""
        roots = list(self._roots.values())
        checked = checks.check_item(
            item.known, item.keepers, roots, kind=self._plan.kind, cancel=self._is_cancelled
        )
        self._backend.check(item.file.path, checked.root)
        self._manifest(checked.root)
        planned = self._backend.plan_destination(item.file.path, checked.root, self._folder)
        return checked, planned

    def _is_cancelled(self) -> bool:
        return self._job.cancelled

    def _manifest(self, root: Root) -> Path:
        path = self._manifests.get(root.id)
        if path is None:
            path = self._manifests[root.id] = manifest.prepare(root, self._folder)
        return path

    def _new_operation(
        self, item: PlanItem, checked: CheckedItem, planned: PlannedRemoval
    ) -> NewOperation:
        return NewOperation(
            action=OpAction.REMOVE,
            backend=self._backend.name,
            src=planned.src,
            dst=planned.dst,
            file_id=item.file.id,
            signature=checked.file.signature,
            full_hash=checked.file.full_hash,
            keeper_path=checked.keeper.path,
            detail={
                ROOT_ID: checked.root.id,
                SESSION: self._folder,
                PLANNED: dict(planned.detail),
                MANIFEST: str(self._manifests[checked.root.id]),
                GROUP_ID: item.group_id,
            },
        )

    def _done(self, item: PlanItem, op_id: int, stored: StoredFile) -> ItemResult:
        op = self._log.repo.get_operation(op_id)

        def mark_missing() -> None:
            self._files.set_status([item.file.id], FileStatus.MISSING)

        self._log.settle(
            op,
            OpState.DONE,
            dst=stored.dst,
            detail={STORED: dict(stored.detail)},
            also=mark_missing,
        )
        self._freed += item.frees
        return self._add(item, op_id, OpState.DONE, stored=stored.dst)

    def _refused(
        self, item: PlanItem, state: OpState, code: str | None, message: str
    ) -> ItemResult:
        """Log an item that was refused before anything was planned for it."""
        new = NewOperation(
            action=OpAction.REMOVE,
            backend=self._backend.name,
            src=item.file.path,
            file_id=item.file.id,
            signature=item.file.signature,
            full_hash=item.full_hash,
            detail={ROOT_ID: item.root.id, GROUP_ID: item.group_id, CODE: code},
        )
        self._log.log_settled(self._session_id, new, state, message)
        return self._add(item, None, state, code=code, message=message)

    def _add(
        self,
        item: PlanItem,
        op_id: int | None,
        state: OpState,
        *,
        code: str | None = None,
        message: str = "",
        stored: Path | None = None,
    ) -> ItemResult:
        result = ItemResult(item.file.id, item.file.path, state, op_id, stored, code, message)
        self._results.append(result)
        return result


def _other_half(why: str) -> str:
    """Why an item of a Live Photo is left alone because of another item of it."""
    return f"the other half of this Live Photo cannot be removed: {why}"


def item_codes(report: ExecutionReport) -> dict[int, str | None]:
    """File id to refusal code, for skipped items. A convenience for interfaces and tests."""
    return {result.file_id: result.code for result in report.skipped}


__all__: Sequence[str] = ["ExecutionReport", "ItemResult", "execute", "item_codes"]
