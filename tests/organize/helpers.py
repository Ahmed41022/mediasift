"""Building blocks for the date tests: records of files that need not exist."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from mediasift.core.types import FileRecord, FileSignature, MediaMetadata, MediaType

LATEST = datetime(2026, 1, 1)
"""``not_after`` for the tests, so they do not depend on today's date."""


def record(name: str, *, folder: str = "", root_id: int = 1, mtime_ns: int = 0) -> FileRecord:
    rel = Path(folder) / name
    return FileRecord(
        id=1,
        root_id=root_id,
        path=Path("library") / rel,
        rel_path=rel,
        media_type=MediaType.VIDEO if name.endswith(".mp4") else MediaType.IMAGE,
        signature=FileSignature(100, mtime_ns),
    )


def exif(
    taken: datetime,
    *,
    offset: str | None = None,
    make: str | None = None,
    model: str | None = None,
    source: str = "exif",
) -> MediaMetadata:
    extra: dict[str, Any] = {"has_exif": True}
    if offset is not None:
        extra["utc_offset"] = offset
    return MediaMetadata(
        taken_at=taken, taken_source=source, camera_make=make, camera_model=model, extra=extra
    )
