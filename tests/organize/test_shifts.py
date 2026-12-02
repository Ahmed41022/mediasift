"""Date shifts: which files they cover, what they change, and that removing one undoes it."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mediasift.core.types import FileRecord, FileSignature, MediaMetadata, MediaType, Root
from mediasift.db.connection import Database
from mediasift.db.dates import DateShift, DateShiftsRepo, ShiftScope
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo
from mediasift.organize.dates import DateSource, resolve_date, resolve_dates
from tests.organize.helpers import LATEST, exif, record

TAKEN = datetime(2024, 6, 1, 9, 30)
HOUR = 3600


def camera(
    seconds: int = HOUR, *, start: datetime | None = None, end: datetime | None = None
) -> DateShift:
    return DateShift(
        1, ShiftScope.CAMERA, seconds, "Canon", "EOS 5D", taken_from=start, taken_until=end
    )


def root_shift(root_id: int = 1, seconds: int = HOUR, shift_id: int = 2) -> DateShift:
    return DateShift(shift_id, ShiftScope.ROOT, seconds, root_id=root_id)


def folder_shift(folder: str, *, case_sensitive: bool = True, seconds: int = HOUR) -> DateShift:
    key = folder.encode() if case_sensitive else folder.casefold().encode()
    return DateShift(
        3,
        ShiftScope.FOLDER,
        seconds,
        root_id=1,
        folder=Path(folder),
        folder_key=key,
        case_sensitive=case_sensitive,
    )


def shifted_by(file: FileRecord, meta: MediaMetadata | None, *shifts: DateShift) -> int:
    info = resolve_date(file, meta, shifts, not_after=LATEST)
    assert info.unshifted == (TAKEN if meta is not None else info.local)
    assert info.shift_seconds == sum(s.seconds for s in shifts if s.id in info.shift_ids)
    return info.shift_seconds


# --- which files a shift covers ---


@pytest.mark.parametrize(
    ("make", "model", "covered"),
    [
        ("Canon", "EOS 5D", True),
        ("CANON ", "eos  5d", True),  # EXIF pads and capitalises as it likes
        ("Canon", "EOS 6D", False),
        ("Nikon", "EOS 5D", False),
        (None, "EOS 5D", False),
        (None, None, False),
    ],
)
def test_camera_shift(make: str | None, model: str | None, covered: bool) -> None:
    meta = exif(TAKEN, make=make, model=model)
    assert shifted_by(record("a.jpg"), meta, camera()) == (HOUR if covered else 0)


def test_camera_shift_with_a_model_only() -> None:
    shift = DateShift(1, ShiftScope.CAMERA, HOUR, "", "Phone X")
    assert shifted_by(record("a.jpg"), exif(TAKEN, model="Phone X"), shift) == HOUR
    assert shifted_by(record("a.jpg"), exif(TAKEN, make="A", model="Phone X"), shift) == 0


def test_root_shift() -> None:
    meta = exif(TAKEN)
    assert shifted_by(record("a.jpg", root_id=1), meta, root_shift(1)) == HOUR
    assert shifted_by(record("a.jpg", root_id=2), meta, root_shift(1)) == 0


@pytest.mark.parametrize(
    ("folder", "covered"),
    [
        ("Trip/day 1", True),
        ("Trip/day 1/raw", True),
        ("Trip", False),
        ("Trip/day 10", False),  # a name that starts the same is another folder
        ("Other/Trip/day 1", False),
        ("", False),
    ],
)
def test_folder_shift(folder: str, covered: bool) -> None:
    file = record("a.jpg", folder=folder)
    assert shifted_by(file, exif(TAKEN), folder_shift("Trip/day 1")) == (HOUR if covered else 0)


def test_folder_shift_of_another_root() -> None:
    file = record("a.jpg", folder="Trip/day 1", root_id=2)
    assert shifted_by(file, exif(TAKEN), folder_shift("Trip/day 1")) == 0


def test_folder_shift_follows_the_roots_case_rule() -> None:
    file = record("a.jpg", folder="TRIP/Day 1")
    assert shifted_by(file, exif(TAKEN), folder_shift("Trip/day 1", case_sensitive=False)) == HOUR
    assert shifted_by(file, exif(TAKEN), folder_shift("Trip/day 1", case_sensitive=True)) == 0


@pytest.mark.parametrize(
    ("start", "end", "covered"),
    [
        (TAKEN, None, True),  # the start is included
        (None, TAKEN, False),  # the end is not
        (TAKEN - timedelta(days=1), TAKEN + timedelta(seconds=1), True),
        (TAKEN + timedelta(seconds=1), None, False),
        (None, TAKEN + timedelta(seconds=1), True),
    ],
)
def test_time_window(start: datetime | None, end: datetime | None, covered: bool) -> None:
    shift = camera(start=start, end=end)
    meta = exif(TAKEN, make="Canon", model="EOS 5D")
    assert shifted_by(record("a.jpg"), meta, shift) == (HOUR if covered else 0)


def test_window_is_compared_before_shifting() -> None:
    # Both windows hold the unshifted date only: one shift must not push a file into or
    # out of another's window.
    first = DateShift(1, ShiftScope.ROOT, 10 * HOUR, root_id=1, taken_until=TAKEN + timedelta(1))
    second = DateShift(2, ShiftScope.ROOT, HOUR, root_id=1, taken_until=TAKEN + timedelta(hours=1))
    info = resolve_date(record("a.jpg"), exif(TAKEN), [first, second])
    assert (info.shift_seconds, info.shift_ids, info.local) == (
        11 * HOUR,
        (1, 2),
        TAKEN + timedelta(hours=11),
    )


def test_shifts_add_up_and_say_so() -> None:
    meta = exif(TAKEN, offset="+02:00", make="Canon", model="EOS 5D")
    info = resolve_date(
        record("a.jpg", folder="Trip/day 1"),
        meta,
        [camera(), folder_shift("Trip/day 1", seconds=-30)],
    )
    assert info.shifted
    assert (info.local, info.shift_seconds, info.shift_ids, info.utc_offset) == (
        TAKEN + timedelta(seconds=HOUR - 30),
        HOUR - 30,
        (1, 3),
        timedelta(hours=2),
    )
    assert info.unshifted == TAKEN


def test_shifts_apply_to_container_dates() -> None:
    meta = MediaMetadata(taken_at=TAKEN, taken_source="container")
    info = resolve_date(record("v.mp4"), meta, [root_shift()])
    assert (info.source, info.local) == (DateSource.CONTAINER, TAKEN + timedelta(hours=1))


def test_shifts_never_change_names_or_modified_times() -> None:
    shifts = [root_shift(), folder_shift("Trip")]
    named = resolve_date(record("IMG_20240601_093000.jpg", folder="Trip"), None, shifts)
    assert (named.source, named.local, named.shift_ids) == (DateSource.FILENAME, TAKEN, ())
    modified = resolve_date(record("a.jpg", folder="Trip", mtime_ns=10**18), None, shifts)
    assert (modified.source, modified.shift_seconds) == (DateSource.MODIFIED, 0)


def test_conflicts_are_judged_after_the_shift() -> None:
    # The camera's clock was a year behind; the phone that named the file was right.
    year = 366 * 24 * HOUR
    meta = exif(TAKEN - timedelta(seconds=year), make="Canon", model="EOS 5D")
    name = record("IMG_20240601_093000.jpg")
    assert resolve_date(name, meta, not_after=LATEST).conflict is not None
    fixed = resolve_date(name, meta, [camera(year)], not_after=LATEST)
    assert (fixed.local, fixed.conflict) == (TAKEN, None)


def test_a_shift_beyond_the_calendar_is_not_applied() -> None:
    info = resolve_date(record("a.jpg"), exif(datetime(9999, 12, 31, 23, 30)), [root_shift()])
    assert (info.local, info.shift_ids) == (datetime(9999, 12, 31, 23, 30), ())


# --- through the library ---


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database.open(tmp_path / "library") as database:
        yield database


@pytest.fixture
def root(db: Database, tmp_path: Path) -> Root:
    (tmp_path / "photos").mkdir()
    return RootsRepo(db).add(tmp_path / "photos")


def index(db: Database, root: Root, files: dict[str, MediaMetadata | None]) -> list[FileRecord]:
    scan = ScansRepo(db).start()
    found = [
        FoundFile(root.id, name, MediaType.IMAGE, FileSignature(10, 7 * 10**18, 1, n + 1))
        for n, name in enumerate(files)
    ]
    repo = FilesRepo(db)
    repo.upsert_many(found, scan)
    known = repo.find_by_paths(root.id, list(files))
    records = [known[str(Path(name))] for name in files]
    MetadataRepo(db).put_many(
        MetadataValue(record.id, "test", 1, meta, 10, 7 * 10**18)
        for record, meta in zip(records, files.values(), strict=True)
        if meta is not None
    )
    return records


def dates(db: Database, records: list[FileRecord]) -> list[tuple[datetime, DateSource]]:
    return [(info.local, info.source) for _, info in resolve_dates(db, records, not_after=LATEST)]


def test_stored_shifts_apply_and_removing_one_undoes_it(db: Database, root: Root) -> None:
    canon = exif(TAKEN, make="Canon", model="EOS 5D")
    records = index(
        db,
        root,
        {
            "Trip/a.jpg": canon,
            "Trip/IMG_20240601_093000.jpg": None,
            "Home/b.jpg": exif(TAKEN),
        },
    )
    shifts = DateShiftsRepo(db)
    before = dates(db, records)
    by_camera = shifts.add_camera("Canon", "EOS 5D", HOUR)
    by_folder = shifts.add_folder(root.id, "Trip", 60)
    by_root = shifts.add_root(root.id, 1, taken_from=TAKEN + timedelta(minutes=1))
    assert dates(db, records) == [
        (TAKEN + timedelta(seconds=HOUR + 60), DateSource.EXIF),
        (TAKEN, DateSource.FILENAME),
        (TAKEN, DateSource.EXIF),
    ]
    shifts.remove(by_folder.id)
    assert dates(db, records)[0] == (TAKEN + timedelta(hours=1), DateSource.EXIF)
    shifts.remove(by_camera.id)
    shifts.remove(by_root.id)
    assert dates(db, records) == before
    assert before[0] == (TAKEN, DateSource.EXIF)


def test_many_files_take_few_queries(
    db: Database, root: Root, monkeypatch: pytest.MonkeyPatch
) -> None:
    count = 1234
    records = index(db, root, {f"f{n}.jpg": exif(TAKEN) for n in range(count)})
    DateShiftsRepo(db).add_root(root.id, HOUR)
    queries = 0
    real = Database.execute

    def counting(self: Database, *args: object, **kwargs: object) -> object:
        nonlocal queries
        queries += 1
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Database, "execute", counting)
    found = list(resolve_dates(db, iter(records), not_after=LATEST))
    assert [file.id for file, _ in found] == [record.id for record in records]
    assert {info.local for _, info in found} == {TAKEN + timedelta(hours=1)}
    assert queries <= 5  # the shifts, then metadata 500 files at a time
