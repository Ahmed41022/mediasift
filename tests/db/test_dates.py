"""Stored date shifts, and the migration that adds them."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediasift.core.errors import LibraryError
from mediasift.core.types import Root
from mediasift.db.connection import BACKUP_FOLDER, DATABASE_FILE, Database
from mediasift.db.dates import DateShift, DateShiftsRepo, ShiftScope
from mediasift.db.migrate import load_migrations
from mediasift.db.roots import RootsRepo

START = datetime(2024, 6, 1, 9, 0)
END = datetime(2024, 6, 3)


@pytest.fixture
def shifts(db: Database) -> DateShiftsRepo:
    return DateShiftsRepo(db)


def test_camera_shift(shifts: DateShiftsRepo) -> None:
    shift = shifts.add_camera(" Canon ", "EOS 5D", -3600, note="clock not set after travel")
    assert shift == DateShift(
        id=shift.id,
        scope=ShiftScope.CAMERA,
        seconds=-3600,
        camera_make="Canon",
        camera_model="EOS 5D",
        note="clock not set after travel",
        created_at=shift.created_at,
    )
    assert shift.created_at
    assert shifts.add_camera(None, "Phone", 5).camera_make == ""


def test_root_and_folder_shifts(shifts: DateShiftsRepo, root: Root) -> None:
    whole = shifts.add_root(root.id, 60, taken_from=START, taken_until=END)
    assert (whole.scope, whole.root_id, whole.taken_from, whole.taken_until) == (
        ShiftScope.ROOT,
        root.id,
        START,
        END,
    )
    folder = shifts.add_folder(root.id, Path("Trip") / "Day 1", 60, taken_from=START)
    assert (folder.scope, folder.folder, folder.taken_from, folder.taken_until) == (
        ShiftScope.FOLDER,
        Path("Trip/Day 1"),
        START,
        None,
    )
    expected = b"Trip/Day 1" if root.case_sensitive else b"trip/day 1"
    assert (folder.folder_key, folder.case_sensitive) == (expected, root.case_sensitive)


def test_list_get_remove(shifts: DateShiftsRepo, root: Root) -> None:
    first = shifts.add_camera("A", "B", 1)
    second = shifts.add_root(root.id, 2)
    assert shifts.list() == [first, second]
    assert shifts.get(second.id) == second
    assert shifts.remove(first.id) == first
    assert shifts.list() == [second]
    with pytest.raises(LibraryError, match="no date shift"):
        shifts.remove(first.id)
    third = shifts.add_camera("A", "B", 1)
    assert third.id > second.id  # ids are never reused


def test_removing_a_root_removes_its_shifts(
    db: Database, shifts: DateShiftsRepo, make_root: Callable[[str], Root]
) -> None:
    gone, kept = make_root("gone"), make_root("kept")
    shifts.add_folder(gone.id, "x", 1)
    shifts.add_root(gone.id, 1)
    survivor = shifts.add_root(kept.id, 1)
    camera = shifts.add_camera("A", "B", 1)
    with db.transaction():
        db.execute("DELETE FROM roots WHERE id = ?", (gone.id,))
    assert shifts.list() == [survivor, camera]


@pytest.mark.parametrize("seconds", [0, 3_155_760_001, -3_155_760_001, True, 1.5])
def test_bad_amounts(shifts: DateShiftsRepo, seconds: int) -> None:
    with pytest.raises(LibraryError, match="date shift"):
        shifts.add_camera("A", "B", seconds)
    assert shifts.list() == []


@pytest.mark.parametrize(
    ("start", "end"),
    [(END, START), (START, START), (START.replace(tzinfo=UTC), None), (None, END.astimezone())],
)
def test_bad_windows(shifts: DateShiftsRepo, start: datetime | None, end: datetime | None) -> None:
    with pytest.raises(LibraryError, match="window"):
        shifts.add_camera("A", "B", 1, taken_from=start, taken_until=end)


def test_bad_targets(shifts: DateShiftsRepo, root: Root, tmp_path: Path) -> None:
    with pytest.raises(LibraryError, match="make or model"):
        shifts.add_camera(" ", None, 1)
    with pytest.raises(LibraryError, match="no folder with number"):
        shifts.add_root(999, 1)
    with pytest.raises(LibraryError, match="no folder with number"):
        shifts.add_folder(999, "x", 1)
    for folder in ("", ".", "../x", "a/../../b", str(tmp_path / "photos" / "x")):
        with pytest.raises(LibraryError, match="not a folder below a root"):
            shifts.add_folder(root.id, folder, 1)
    assert shifts.list() == []


@pytest.mark.parametrize(
    "values",
    [
        "'camera', NULL, NULL, 1, NULL, NULL",  # a camera shift without a camera
        "'camera', 'A', 'B', 1, NULL, NULL",  # ... with a root
        "'root', NULL, NULL, NULL, NULL, NULL",  # a root shift without a root
        "'root', 'A', 'B', 1, NULL, NULL",  # ... with a camera
        "'folder', NULL, NULL, 1, NULL, NULL",  # a folder shift without a folder
        "'folder', NULL, NULL, 1, x'', x''",
        "'root', NULL, NULL, 1, x'61', x'61'",  # a root shift with a folder
        "'everything', NULL, NULL, 1, NULL, NULL",
    ],
)
def test_the_table_refuses_inconsistent_rows(db: Database, root: Root, values: str) -> None:
    sql = (
        "INSERT INTO date_shifts (scope, camera_make, camera_model, root_id, folder, folder_key,"
        f" seconds, created_at) VALUES ({values.replace(' 1,', f' {root.id},')}, 5, 'now')"
    )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(sql)


def test_the_table_refuses_bad_amounts_and_windows(db: Database) -> None:
    insert = (
        "INSERT INTO date_shifts (scope, camera_make, camera_model, seconds, taken_from,"
        " taken_until, created_at) VALUES ('camera', 'A', 'B', ?, ?, ?, 'now')"
    )
    for row in [(0, None, None), (4_000_000_000, None, None), (1, "2024-06-02", "2024-06-01")]:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            db.execute(insert, row)


def test_migration_upgrades_an_existing_library(library: Path, tmp_path: Path) -> None:
    shipped = load_migrations()
    older = [m for m in shipped if m.version < 3]
    (tmp_path / "photos").mkdir()
    with Database.open(library, migrations=older) as db:
        root = RootsRepo(db).add(tmp_path / "photos")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "date_shifts" not in tables
    with Database.open(library) as db:
        assert RootsRepo(db).list() == [root]  # what was there stays
        shift = DateShiftsRepo(db).add_folder(root.id, "Trip", 3600)
        assert DateShiftsRepo(db).list() == [shift]
        versions = [row[0] for row in db.execute("SELECT version FROM schema_migrations")]
        assert versions == [m.version for m in shipped]
    (backup,) = (library / BACKUP_FOLDER).glob("library-v2-*.db")
    conn = sqlite3.connect(backup)
    try:
        assert conn.execute("SELECT count(*) FROM roots").fetchone() == (1,)
    finally:
        conn.close()
    assert (library / DATABASE_FILE).is_file()
