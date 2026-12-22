"""Write-ahead logging of actions: the database log and the manifest, kept in step.

Order for every operation:

1. ``log_pending``: the row is committed as ``pending`` (database first, it is the authority),
   then the manifest line is synced. Only then may the file be touched.
2. ``settle``: the outcome is committed, together with any index change in the same
   transaction, then the manifest line is synced.

A crash between the steps leaves ``pending`` rows, which ``recovery.recover`` settles by
looking at the disk. A manifest that cannot be written before a move stops that move; one that
cannot be written after it is reported, because the database already holds the truth.

What an operation's ``detail`` holds (all plain JSON):

* ``root_id`` and ``session`` (the session's folder name): enough to plan the same removal
  again, which recovery needs to ask the backend where the file is;
* ``planned`` and ``stored``: the backend's own details (guard, ``.trashinfo``);
* ``manifest``: the manifest the operation's events go to;
* ``group_id``, ``nlink``; ``code`` of a refusal; ``path`` of a file that needs attention;
* ``undo_of``: for a restore, the id of the removal or move it undoes; ``renamed`` when the
  file came back under another name. For the removal that puts an organized copy into the
  quarantine, the id of the copy;
* organizing: ``target_root_id``, the root the file goes to (``root_id`` is the one it comes
  from); ``planned.temp``, the temporary name of a copy; ``copy_op``, on the removal of an
  original that was copied, the id of the copy.
* import: ``target_root_id`` and ``planned.temp`` as for a copy (there is no ``root_id``: the
  source is outside the library); ``imported_id``, once done, the index row of the new file.
  Undo sends the imported file to the quarantine with a ``remove`` whose ``undo_of`` is the
  import and whose ``root_id`` is the target root.
* fixing tags: ``planned.temp``, where the new file waited beside the original, and
  ``planned.tagged_hash``, its full hash; ``tagged``, its size, time and identity. ``src`` is
  the file's place and ``dst`` the original's in the quarantine; ``signature`` and
  ``full_hash`` are the original's. ``changes`` holds each field's old and new text. The
  ``restore`` that undoes it has the same ``tagged`` and ``planned.tagged_hash``, and
  ``planned.away``, where the new file goes.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from mediasift.actions import manifest
from mediasift.actions.backends.base import PlannedRemoval, StoredFile
from mediasift.actions.manifest import ManifestEntry
from mediasift.core.errors import ActionError
from mediasift.core.types import FileSignature, Root
from mediasift.db._util import now
from mediasift.db.connection import Database
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    Operation,
    OpLogRepo,
    OpSession,
    OpState,
    SessionKind,
    SessionState,
)

log = logging.getLogger(__name__)

ROOT_ID = "root_id"
SESSION = "session"
PLANNED = "planned"
STORED = "stored"
MANIFEST = "manifest"
GROUP_ID = "group_id"
CODE = "code"
WHERE = "path"
UNDO_OF = "undo_of"
RENAMED = "renamed"
FOLDER = "folder"
TARGET_ROOT_ID = "target_root_id"
TEMP = "temp"
COPY_OP = "copy_op"
IMPORTED_ID = "imported_id"
AWAY = "away"
TAGGED = "tagged"
TAGGED_HASH = "tagged_hash"
CHANGES = "changes"

__all__ = [
    "NewOperation",
    "OpAction",
    "OpSession",
    "OpState",
    "Operation",
    "OperationLog",
    "SessionKind",
    "SessionState",
    "new_folder_name",
    "planned_removal",
    "stored_file",
]


def new_folder_name(session_id: int) -> str:
    """The session's folder in each quarantine.

    The time and a random part keep it unique when a library is created again and its ids
    start over in a root that still holds an older quarantine.
    """
    return f"{datetime.now():%Y%m%d-%H%M%S}-{session_id}-{secrets.token_hex(3)}"


class OperationLog:
    """The operation log of one library, with the manifests of its sessions."""

    def __init__(self, db: Database) -> None:
        self.repo = OpLogRepo(db)
        self._db = db
        self.problems: list[str] = []

    def log_pending(self, session_id: int, new: NewOperation, *, strict: bool = True) -> Operation:
        """Commit the operation, then its manifest line.

        ``strict``: when the manifest cannot be written, the row is settled as failed and
        ``ActionError`` raised, so nothing moves. Restores pass False: a manifest that cannot
        be updated must not keep a file from coming back; the database still logs it ahead.
        """
        op = self.repo.add_operation(session_id, new)
        try:
            self._append(op, strict=strict)
        except ActionError as exc:
            self.repo.finish_operation(op.id, OpState.FAILED, error=str(exc))
            raise
        return op

    def log_settled(self, session_id: int, new: NewOperation, state: OpState, error: str) -> None:
        """Record an item that was refused before anything was planned for it."""
        self.repo.add_operation(session_id, new, state=state, error=error)

    def settle(
        self,
        op: Operation,
        state: OpState,
        *,
        dst: Path | None = None,
        detail: Mapping[str, Any] | None = None,
        error: str | None = None,
        also: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> Operation:
        """Commit the outcome (and ``also``, an index change, atomically), then the manifest.

        What ``also`` returns, such as the id of a new index row, is added to the detail. It
        runs first, inside the same transaction, so either both are committed or neither.
        """
        with self._db.transaction():
            extra = also() if also is not None else None
            merged = {**(detail or {}), **(extra or {})}
            settled = self.repo.finish_operation(op.id, state, dst=dst, detail=merged, error=error)
        self._append(settled, strict=False)
        return settled

    def note(self, op: Operation, event: OpState) -> None:
        """Add an event of ``op`` to its manifest without changing the database."""
        self._append(op, strict=False, event=event)

    def _append(self, op: Operation, *, strict: bool, event: OpState | None = None) -> None:
        target = op.detail.get(MANIFEST)
        if not isinstance(target, str):
            return
        try:
            manifest.append(Path(target), entry_for(op, event or op.state))
        except ActionError as exc:
            if strict:
                raise
            # The database holds the truth; a rescue without it would miss this event.
            message = f"the manifest {target} lacks an event of operation {op.id}: {exc}"
            log.warning("%s", message)
            self.problems.append(message)


def entry_for(op: Operation, event: OpState) -> ManifestEntry:
    """The manifest line for an event of an operation."""
    sig = op.signature
    extra = {**_strings(op.detail.get(PLANNED)), **_strings(op.detail.get(STORED))}
    return ManifestEntry(
        event=event.value,
        session=str(op.detail.get(SESSION, "")),
        session_id=op.session_id,
        operation_id=op.id,
        seq=op.seq,
        action=op.action.value,
        backend=op.backend,
        src=op.src,
        dst=op.dst,
        size=None if sig is None else sig.size,
        mtime_ns=None if sig is None else sig.mtime_ns,
        dev=None if sig is None else sig.dev,
        inode=None if sig is None else sig.inode,
        full_hash=op.full_hash,
        keeper=op.keeper_path,
        time=now(),
        extra=extra,
    )


def planned_removal(op: Operation, root: Root) -> PlannedRemoval:
    """The removal as it was planned, rebuilt from the log."""
    if op.dst is None:
        raise ActionError(f"operation {op.id} has no planned destination")
    session = op.detail.get(SESSION)
    if not isinstance(session, str):
        raise ActionError(f"operation {op.id} does not name its session folder")
    return PlannedRemoval(op.src, op.dst, root, session, _strings(op.detail.get(PLANNED)))


def stored_file(op: Operation) -> StoredFile:
    """Where a removal put its file, rebuilt from the log."""
    if op.dst is None:
        raise ActionError(f"operation {op.id} has no stored place")
    return StoredFile(op.dst, _strings(op.detail.get(STORED)))


def root_id_of(op: Operation) -> int | None:
    """The root an operation acted in."""
    return number_in(op, ROOT_ID)


def number_in(op: Operation, key: str) -> int | None:
    """A whole number in the detail of an operation, such as a root or an operation id."""
    value = op.detail.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def temp_of(op: Operation) -> Path | None:
    """The temporary name of a copy, as it was planned."""
    value = _strings(op.detail.get(PLANNED)).get(TEMP)
    return None if value is None else Path(value)


def away_of(op: Operation) -> Path | None:
    """Where undoing a tag fix puts the file with the fixed tags, as it was planned."""
    value = _strings(op.detail.get(PLANNED)).get(AWAY)
    return None if value is None else Path(value)


def tagged_file(signature: FileSignature) -> dict[str, int]:
    """What the log keeps about a file with fixed tags, besides its hash."""
    return {
        "size": signature.size,
        "mtime_ns": signature.mtime_ns,
        "dev": signature.dev,
        "inode": signature.inode,
    }


def tagged_of(op: Operation) -> tuple[FileSignature, bytes] | None:
    """The file with fixed tags: its signature and full hash; None when the log lacks them."""
    found, digest = op.detail.get(TAGGED), _strings(op.detail.get(PLANNED)).get(TAGGED_HASH)
    if not isinstance(found, Mapping) or digest is None:
        return None
    numbers = [found.get(key) for key in ("size", "mtime_ns", "dev", "inode")]
    if not all(isinstance(number, int) for number in numbers):
        return None
    try:
        return FileSignature(*(int(number or 0) for number in numbers)), bytes.fromhex(digest)
    except ValueError:
        return None


def _strings(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): os.fspath(item) for key, item in value.items() if isinstance(item, str)}
