"""Tiny synthetic candidates: no files, no database."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from mediasift.core.types import (
    FileRecord,
    FileSignature,
    FileStatus,
    MediaMetadata,
    MediaType,
    Root,
)
from mediasift.keeper.engine import Candidate

ROOT = Root(1, Path("/library"), case_sensitive=True)
# 2021-01-01 00:00:00 UTC
BASE_MTIME_NS = 1_609_459_200 * 10**9


def cand(
    file_id: int,
    rel: str = "",
    *,
    root: Root = ROOT,
    meta: MediaMetadata | None = None,
    size: int = 1000,
    mtime_ns: int = BASE_MTIME_NS,
    inode: int = 0,
    nlink: int = 1,
    features: Mapping[str, bytes] | None = None,
    media: MediaType = MediaType.IMAGE,
    status: FileStatus = FileStatus.PRESENT,
) -> Candidate:
    """A candidate named ``rel`` (default ``file<id>.jpg``) below ``root``."""
    rel_path = Path(rel or f"file{file_id}.jpg")
    record = FileRecord(
        id=file_id,
        root_id=root.id,
        path=root.path / rel_path,
        rel_path=rel_path,
        media_type=media,
        signature=FileSignature(size, mtime_ns, 1 if inode else 0, inode, nlink),
        status=status,
    )
    return Candidate(record, meta, root, dict(features or {}))
