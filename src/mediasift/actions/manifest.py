"""A manifest beside the quarantined files, so they can be restored without the database.

One JSONL file per session and root: ``<root>/.mediasift-quarantine/<session>/manifest.jsonl``
(the guard folder of the Recycle Bin and the Trash backends uses the same place). Each event of
an operation is one line, written, flushed and synced before the program goes on: the
``pending`` line before the file moves, the outcome after.

It holds only what restoring needs: paths, hashes, sizes, identities and times. A torn last
line, left by a crash in the middle of a write, is ignored when reading.

Organizing writes there too: each move or copy goes to the manifest of the root the file
comes from, so an organized file can be found by its old place without the database. Fixing
tags writes one operation for its two moves: ``src`` is the file's place, ``dst`` the
original's in the quarantine, and ``extra`` has the temporary name and the hash of the file
with the new tags.
"""

from __future__ import annotations

import json
import os
import stat as stat_module
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mediasift.actions.backends import base
from mediasift.actions.backends.base import PlannedRemoval
from mediasift.actions.backends.quarantine import make_quarantine_folder
from mediasift.core.errors import ActionError
from mediasift.core.paths import display_path, fs_path
from mediasift.core.types import Root

MANIFEST_NAME = "manifest.jsonl"
VERSION = 1


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    """One event of one operation.

    ``event`` is the state the operation reached (``pending``, ``done``, ``failed``,
    ``skipped``, ``needs_attention``, ``undone``). ``src`` is where the file was before the
    operation, ``dst`` where it went or is planned to go. ``extra`` holds the backend's own
    places, such as the guard of the Recycle Bin.
    """

    event: str
    session: str
    session_id: int
    operation_id: int
    seq: int
    action: str
    backend: str
    src: Path
    dst: Path | None
    size: int | None
    mtime_ns: int | None
    dev: int | None
    inode: int | None
    full_hash: bytes | None
    keeper: Path | None
    time: str
    extra: Mapping[str, str] = field(default_factory=dict)


def manifest_path(root: Root, session: str) -> Path:
    """Where the manifest of a session lies in one root."""
    return base.session_folder(root, session) / MANIFEST_NAME


def prepare(root: Root, session: str) -> Path:
    """Create the session folder and an empty manifest, if they are not there yet.

    Done before any destination is planned, so that no removed file can be given the
    manifest's name.
    """
    path = manifest_path(root, session)
    make_quarantine_folder(PlannedRemoval(path, path, root, session))
    _write(path, b"")
    return path


def append(path: Path, entry: ManifestEntry) -> None:
    """Add one line and make it durable before returning."""
    line = json.dumps(_encode(entry), ensure_ascii=True, allow_nan=False) + "\n"
    _write(path, line.encode("ascii"))


def read_manifest(path: Path) -> list[ManifestEntry]:
    """Every readable entry, in the order written. Needs nothing but the file."""
    try:
        with open(fs_path(path), "rb") as file:
            lines = file.read().split(b"\n")
    except OSError as exc:
        raise ActionError(f"cannot read {display_path(path)}: {exc.strerror or exc}") from exc
    entries = []
    for line in lines:
        entry = _parse(line)
        if entry is not None:
            entries.append(entry)
    return entries


def latest_events(entries: list[ManifestEntry]) -> dict[int, ManifestEntry]:
    """The last event of each operation, by operation id."""
    return {entry.operation_id: entry for entry in entries}


# --- writing ------------------------------------------------------------------------


def _write(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    if sys.platform == "win32":
        flags |= os.O_BINARY
    else:
        flags |= os.O_NOFOLLOW
    try:
        handle = os.open(fs_path(path), flags, 0o600)
        try:
            if not stat_module.S_ISREG(os.fstat(handle).st_mode):
                raise ActionError(f"{display_path(path)} is not a regular file")
            written = 0
            while written < len(data):
                written += os.write(handle, data[written:])
            os.fsync(handle)
        finally:
            os.close(handle)
    except OSError as exc:
        raise ActionError(f"cannot write {display_path(path)}: {exc.strerror or exc}") from exc


def _encode(entry: ManifestEntry) -> dict[str, Any]:
    return {
        "v": VERSION,
        "event": entry.event,
        "session": entry.session,
        "session_id": entry.session_id,
        "op": entry.operation_id,
        "seq": entry.seq,
        "action": entry.action,
        "backend": entry.backend,
        "src": os.fspath(entry.src),
        "dst": None if entry.dst is None else os.fspath(entry.dst),
        "size": entry.size,
        "mtime_ns": entry.mtime_ns,
        "dev": entry.dev,
        "inode": entry.inode,
        "full_hash": None if entry.full_hash is None else entry.full_hash.hex(),
        "keeper": None if entry.keeper is None else os.fspath(entry.keeper),
        "time": entry.time,
        "extra": dict(entry.extra),
    }


# --- reading ------------------------------------------------------------------------


def _parse(line: bytes) -> ManifestEntry | None:
    """An entry, or None for a blank, torn or foreign line."""
    if not line.strip():
        return None
    try:
        data = json.loads(line)
        if not isinstance(data, dict) or data.get("v") != VERSION:
            return None
        return _decode(data)
    except (ValueError, TypeError, KeyError):
        return None


def _decode(data: dict[str, Any]) -> ManifestEntry:
    extra = data.get("extra") or {}
    if not isinstance(extra, dict):
        raise TypeError("extra is not an object")
    return ManifestEntry(
        event=str(data["event"]),
        session=str(data["session"]),
        session_id=int(data["session_id"]),
        operation_id=int(data["op"]),
        seq=int(data["seq"]),
        action=str(data["action"]),
        backend=str(data["backend"]),
        src=Path(_text(data["src"])),
        dst=_optional_path(data.get("dst")),
        size=_optional_int(data.get("size")),
        mtime_ns=_optional_int(data.get("mtime_ns")),
        dev=_optional_int(data.get("dev")),
        inode=_optional_int(data.get("inode")),
        full_hash=None if data.get("full_hash") is None else bytes.fromhex(data["full_hash"]),
        keeper=_optional_path(data.get("keeper")),
        time=str(data["time"]),
        extra={str(key): str(value) for key, value in extra.items()},
    )


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("a path must be non-empty text")
    return value


def _optional_path(value: object) -> Path | None:
    return None if value is None else Path(_text(value))


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("expected a whole number")
    return value
