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
    run = _Run(db, plan, job, backends(plan.backend))
    return run.execute()


class _Run:
    def __init__(
        self, db: Database, plan: ActionPlan, job: JobContext, backend: RemovalBackend
    ) -> None:
        self._db = db
        self._plan = plan
        self._job = job
        self._backend = backend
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
            for item in self._plan.items:
                if self._job.cancelled:
                    cancelled = True
                    break
                try:
                    self._one(item)
                except JobCancelled:
                    cancelled = True
                    break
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

    # --- one item ---

    def _one(self, item: PlanItem) -> None:
        try:
            checked, planned = self._prepare(item)
        except SafetyError as exc:
            self._refused(item, OpState.SKIPPED, exc.code, str(exc))
            return
        except ActionError as exc:
            self._refused(item, OpState.FAILED, None, str(exc))
            return
        try:
            op = self._log.log_pending(
                self._session_id, self._new_operation(item, checked, planned)
            )
        except ActionError as exc:
            self._results.append(
                ItemResult(item.file.id, item.file.path, OpState.FAILED, message=str(exc))
            )
            return
        request = RemovalRequest(planned, checked.file.signature, checked.keeper)
        try:
            stored = self._backend.remove(request)
        except fsops.MisplacedFile as exc:
            settled = self._log.settle(
                op, OpState.NEEDS_ATTENTION, detail={WHERE: str(exc.path)}, error=str(exc)
            )
            self._add(item, settled.id, OpState.NEEDS_ATTENTION, message=str(exc), stored=exc.path)
        except SafetyError as exc:
            self._log.settle(op, OpState.SKIPPED, detail={CODE: exc.code}, error=str(exc))
            self._add(item, op.id, OpState.SKIPPED, code=exc.code, message=str(exc))
        except ActionError as exc:
            self._log.settle(op, OpState.FAILED, error=str(exc))
            self._add(item, op.id, OpState.FAILED, message=str(exc))
        else:
            self._done(item, op.id, stored)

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

    def _done(self, item: PlanItem, op_id: int, stored: StoredFile) -> None:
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
        self._add(item, op_id, OpState.DONE, stored=stored.dst)

    def _refused(self, item: PlanItem, state: OpState, code: str | None, message: str) -> None:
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
        self._add(item, None, state, code=code, message=message)

    def _add(
        self,
        item: PlanItem,
        op_id: int | None,
        state: OpState,
        *,
        code: str | None = None,
        message: str = "",
        stored: Path | None = None,
    ) -> None:
        self._results.append(
            ItemResult(item.file.id, item.file.path, state, op_id, stored, code, message)
        )


def item_codes(report: ExecutionReport) -> dict[int, str | None]:
    """File id to refusal code, for skipped items. A convenience for interfaces and tests."""
    return {result.file_id: result.code for result in report.skipped}


__all__: Sequence[str] = ["ExecutionReport", "ItemResult", "execute", "item_codes"]
