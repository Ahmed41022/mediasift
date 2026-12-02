"""Date shifts: stored corrections for cameras whose clock was wrong.

A shift is only a row. Files are never touched: the organizer reads the shifts when it
works out a file's date (``organize.dates``), so removing a shift undoes it completely.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from mediasift.core import paths
from mediasift.core.errors import LibraryError
from mediasift.core.paths import StrPath
from mediasift.db._util import clean_text, now
from mediasift.db.connection import Database
from mediasift.db.roots import RootsRepo

MAX_SHIFT_SECONDS = 3_155_760_000
"""A hundred years: more than any clock is wrong by, and far from datetime's limits."""

_COLUMNS = (
    "s.id, s.scope, s.seconds, s.camera_make, s.camera_model, s.root_id, s.folder,"
    " s.folder_key, r.case_sensitive, s.taken_from, s.taken_until, s.note, s.created_at"
)
_SELECT = f"SELECT {_COLUMNS} FROM date_shifts s LEFT JOIN roots r ON r.id = s.root_id"


class ShiftScope(StrEnum):
    """Which files a shift covers."""

    CAMERA = "camera"
    """Files whose metadata names this camera make and model."""
    ROOT = "root"
    """Every file of one root."""
    FOLDER = "folder"
    """Files in one folder below a root, and in its sub-folders."""


@dataclass(frozen=True, slots=True)
class DateShift:
    """A stored shift. Fields that do not belong to its scope are None.

    ``folder_key`` is the folder's path key under its root's case rule, and
    ``case_sensitive`` is that rule, so a file's place can be compared without a query.
    """

    id: int
    scope: ShiftScope
    seconds: int
    camera_make: str | None = None
    camera_model: str | None = None
    root_id: int | None = None
    folder: Path | None = None
    folder_key: bytes | None = None
    case_sensitive: bool = True
    taken_from: datetime | None = None
    taken_until: datetime | None = None
    note: str = ""
    created_at: str = ""


class DateShiftsRepo:
    """Rows of the date_shifts table."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add_camera(
        self,
        make: str | None,
        model: str | None,
        seconds: int,
        *,
        taken_from: datetime | None = None,
        taken_until: datetime | None = None,
        note: str = "",
    ) -> DateShift:
        """Shift the files of one camera. A missing make or model is stored as empty."""
        make_text, model_text = clean_text(make or "").strip(), clean_text(model or "").strip()
        if not make_text and not model_text:
            raise LibraryError("a camera shift needs the camera's make or model")
        return self._add(
            {
                "scope": ShiftScope.CAMERA.value,
                "camera_make": make_text,
                "camera_model": model_text,
            },
            seconds,
            taken_from,
            taken_until,
            note,
        )

    def add_root(
        self,
        root_id: int,
        seconds: int,
        *,
        taken_from: datetime | None = None,
        taken_until: datetime | None = None,
        note: str = "",
    ) -> DateShift:
        """Shift every file of a root."""
        RootsRepo(self._db).get(root_id)
        return self._add(
            {"scope": ShiftScope.ROOT.value, "root_id": root_id},
            seconds,
            taken_from,
            taken_until,
            note,
        )

    def add_folder(
        self,
        root_id: int,
        folder: StrPath,
        seconds: int,
        *,
        taken_from: datetime | None = None,
        taken_until: datetime | None = None,
        note: str = "",
    ) -> DateShift:
        """Shift the files in a folder below a root (``folder`` is relative to the root)."""
        root = RootsRepo(self._db).get(root_id)
        rel = Path(folder)
        if rel.is_absolute() or rel.drive or rel.root or not rel.parts or ".." in rel.parts:
            raise LibraryError(f"not a folder below a root: {paths.display_path(rel)}")
        return self._add(
            {
                "scope": ShiftScope.FOLDER.value,
                "root_id": root_id,
                "folder": paths.path_to_bytes(rel),
                "folder_key": paths.path_key(rel, case_sensitive=root.case_sensitive),
            },
            seconds,
            taken_from,
            taken_until,
            note,
        )

    def list(self) -> list[DateShift]:
        """Every shift, oldest first."""
        rows = self._db.execute(f"{_SELECT} ORDER BY s.id").fetchall()
        return [_shift(row) for row in rows]

    def get(self, shift_id: int) -> DateShift:
        """A shift by id."""
        row = self._db.execute(f"{_SELECT} WHERE s.id = ?", (shift_id,)).fetchone()
        if row is None:
            raise LibraryError(f"there is no date shift with number {shift_id}")
        return _shift(row)

    def remove(self, shift_id: int) -> DateShift:
        """Delete a shift, which undoes it; return what was removed."""
        with self._db.transaction():
            shift = self.get(shift_id)
            self._db.execute("DELETE FROM date_shifts WHERE id = ?", (shift_id,))
        return shift

    def _add(
        self,
        target: dict[str, Any],
        seconds: int,
        taken_from: datetime | None,
        taken_until: datetime | None,
        note: str,
    ) -> DateShift:
        _check_shift(seconds, taken_from, taken_until)
        values = {
            **target,
            "seconds": seconds,
            "taken_from": _time_text(taken_from),
            "taken_until": _time_text(taken_until),
            "note": clean_text(note),
            "created_at": now(),
        }
        names = ", ".join(values)
        sql = f"INSERT INTO date_shifts ({names}) VALUES ({', '.join(':' + n for n in values)})"
        with self._db.transaction():
            cursor = self._db.execute(sql, values)
            return self.get(cursor.lastrowid or 0)


def _check_shift(seconds: int, start: datetime | None, end: datetime | None) -> None:
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise LibraryError("a date shift is a whole number of seconds")
    if seconds == 0 or abs(seconds) > MAX_SHIFT_SECONDS:
        raise LibraryError("a date shift must be non-zero and at most a hundred years")
    for value in (start, end):
        if value is not None and value.tzinfo is not None:
            raise LibraryError("a shift's time window is in local time, without an offset")
    if start is not None and end is not None and start >= end:
        raise LibraryError("a shift's time window must end after it starts")


def _time_text(value: datetime | None) -> str | None:
    # Always with microseconds, so the stored texts sort like the times they hold.
    return None if value is None else value.isoformat(timespec="microseconds")


def _time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def _shift(row: tuple[Any, ...]) -> DateShift:
    (shift_id, scope, seconds, make, model, root_id, folder, key, sensitive, start, end) = row[:11]
    note, created_at = row[11:]
    return DateShift(
        id=shift_id,
        scope=ShiftScope(scope),
        seconds=seconds,
        camera_make=make,
        camera_model=model,
        root_id=root_id,
        folder=None if folder is None else paths.bytes_to_path(folder),
        folder_key=key,
        case_sensitive=True if sensitive is None else bool(sensitive),
        taken_from=_time(start),
        taken_until=_time(end),
        note=note,
        created_at=created_at,
    )
