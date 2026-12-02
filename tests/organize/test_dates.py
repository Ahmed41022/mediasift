"""Dates from EXIF, file names and modified times; conflicts and offsets."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest

from mediasift.core.types import MediaMetadata
from mediasift.organize.dates import (
    NAME_PATTERNS,
    DateSource,
    date_from_name,
    parse_offset,
    resolve_date,
)
from tests.organize.helpers import LATEST, exif, record

H = timedelta(hours=1)
D = timedelta(days=1)
# 2024-06-01 09:30:00 UTC.
MOMENT = datetime(2024, 6, 1, 9, 30, tzinfo=UTC)
MOMENT_S = 1_717_234_200


# --- file names ---


@pytest.mark.parametrize(
    ("name", "expected", "pattern"),
    [
        ("IMG_20240601_093000.jpg", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("img_20240601_093000.JPG", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("IMG_20240601_093000_HDR.jpg", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("IMG_20240601_093000~2.jpg", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("MVIMG_20240601_093000.jpg", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("PANO_20240601_093000.jpg", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("VID_20240601_093000.mp4", datetime(2024, 6, 1, 9, 30), "android camera"),
        ("VID_20240601_093000456.mp4", datetime(2024, 6, 1, 9, 30, 0, 456000), "android camera"),
        ("PXL_20240601_093000123.jpg", datetime(2024, 6, 1, 9, 30, 0, 123000), "pixel"),
        ("PXL_20240601_093000123.MP.jpg", datetime(2024, 6, 1, 9, 30, 0, 123000), "pixel"),
        (
            "Screenshot_2024-06-01-09-30-00.png",
            datetime(2024, 6, 1, 9, 30),
            "android screenshot",
        ),
        (
            "Screenshot_20240601-093000_Chrome.png",
            datetime(2024, 6, 1, 9, 30),
            "older android screenshot",
        ),
        ("Screenshot 2024-06-01 093000.png", datetime(2024, 6, 1, 9, 30), "windows screenshot"),
        ("2024-06-01 09.30.00.jpg", datetime(2024, 6, 1, 9, 30), "camera upload"),
        ("2024-06-01 09.30.00-1.jpg", datetime(2024, 6, 1, 9, 30), "camera upload"),
        ("signal-2024-06-01-093000.jpg", datetime(2024, 6, 1, 9, 30), "signal"),
        ("signal-2024-06-01-093000_001.jpg", datetime(2024, 6, 1, 9, 30), "signal"),
        ("20240601_093000.jpg", datetime(2024, 6, 1, 9, 30), "date and time"),
        ("20240601_093000(1).mp4", datetime(2024, 6, 1, 9, 30), "date and time"),
    ],
)
def test_names_with_a_time(name: str, expected: datetime, pattern: str) -> None:
    found = date_from_name(name, not_after=LATEST)
    assert found is not None
    assert (found.local, found.utc_offset, found.date_only, found.pattern) == (
        expected,
        None,
        False,
        pattern,
    )


@pytest.mark.parametrize(
    "name",
    ["IMG-20240601-WA0007.jpg", "VID-20240601-WA0012.mp4", "img-20240601-wa0007 (1).jpeg"],
)
def test_whatsapp_names_carry_a_day(name: str) -> None:
    found = date_from_name(name, not_after=LATEST)
    assert found is not None
    assert (found.local, found.date_only, found.pattern) == (datetime(2024, 6, 1), True, "whatsapp")


def test_unix_milliseconds_are_a_moment() -> None:
    found = date_from_name(f"{MOMENT_S}000.jpg", not_after=LATEST)
    assert found is not None
    assert found.pattern == "unix milliseconds"
    assert found.utc_offset is not None
    assert found.local - found.utc_offset == MOMENT.replace(tzinfo=None)
    with_ms = date_from_name(f"{MOMENT_S}789.jpg", not_after=LATEST)
    assert with_ms is not None and with_ms.local.microsecond == 789000


@pytest.mark.parametrize(
    "name",
    [
        "DSC_0001.jpg",
        "IMG_1234.jpg",
        "IMG_0001_20240601.jpg",
        "83920193.jpg",
        "20240601.jpg",
        "4815162342.jpg",
        "12345678901234.jpg",  # fourteen digits: not milliseconds
        "0000000012345.jpg",  # 1970: not a believable time for a file
        "9999999999999.jpg",  # 2286
        "IMG_20240601_0930001234.jpg",  # one digit too many
        "IMG_2024061_093000.jpg",
        "IMG-20240601-WA07.jpg",
        "Screenshot 2024-06-01.png",
        "holiday 2024.jpg",
        "",
    ],
)
def test_names_without_a_date(name: str) -> None:
    assert date_from_name(name, not_after=LATEST) is None


@pytest.mark.parametrize(
    "name",
    [
        "IMG_20241301_093000.jpg",  # month 13
        "IMG_20240001_093000.jpg",  # month 0
        "IMG_20240231_093000.jpg",  # 31 February
        "IMG-20230229-WA0001.jpg",  # 2023 is not a leap year
        "IMG_20240600_093000.jpg",  # day 0
        "IMG_20240601_253000.jpg",  # hour 25
        "IMG_20240601_096000.jpg",  # minute 60
        "Screenshot_2024-06-01-09-30-61.png",  # second 61
        "IMG_19850601_093000.jpg",  # before digital files
        "IMG_00000101_000000.jpg",
        "IMG_20990601_093000.jpg",  # in the future
    ],
)
def test_impossible_dates_are_not_dates(name: str) -> None:
    assert date_from_name(name, not_after=LATEST) is None


def test_leap_day_is_a_date() -> None:
    found = date_from_name("IMG-20240229-WA0001.jpg", not_after=LATEST)
    assert found is not None and found.local == datetime(2024, 2, 29)


def test_future_dates_are_refused_by_default() -> None:
    soon = datetime.now() - H
    later = datetime.now() + 3 * D
    assert date_from_name(soon.strftime("IMG_%Y%m%d_%H%M%S.jpg")) is not None
    assert date_from_name(later.strftime("IMG_%Y%m%d_%H%M%S.jpg")) is None


def test_pattern_names_are_unique() -> None:
    names = [pattern.name for pattern in NAME_PATTERNS]
    assert len(names) == len(set(names))


# --- the order of sources ---


def test_exif_comes_first() -> None:
    meta = exif(datetime(2024, 6, 1, 10, 0, 5))
    info = resolve_date(record("IMG_20240601_093000.jpg", mtime_ns=5), meta, not_after=LATEST)
    assert (info.local, info.source, info.utc_offset, info.conflict) == (
        datetime(2024, 6, 1, 10, 0, 5),
        DateSource.EXIF,
        None,
        None,
    )
    assert not info.shifted and info.unshifted == info.local and info.instant is None


def test_container_dates_are_used_like_exif() -> None:
    taken = datetime(2024, 6, 1, 10, 0, tzinfo=timezone(-4 * H))
    meta = MediaMetadata(taken_at=taken, taken_source="container")
    info = resolve_date(record("VID_20240601_093000.mp4"), meta, not_after=LATEST)
    assert (info.local, info.utc_offset, info.source) == (
        datetime(2024, 6, 1, 10, 0),
        -4 * H,
        DateSource.CONTAINER,
    )
    assert info.instant == datetime(2024, 6, 1, 14, 0, tzinfo=UTC)


def test_unknown_metadata_sources_are_not_trusted() -> None:
    meta = MediaMetadata(taken_at=datetime(2001, 1, 1), taken_source="guess")
    info = resolve_date(record("IMG_20240601_093000.jpg"), meta, not_after=LATEST)
    assert (info.source, info.local) == (DateSource.FILENAME, datetime(2024, 6, 1, 9, 30))


def test_metadata_without_a_date_falls_through() -> None:
    meta = MediaMetadata(width=10, height=10, camera_make="X")
    info = resolve_date(record("IMG-20240601-WA0007.jpg"), meta, not_after=LATEST)
    assert (info.source, info.local, info.date_only, info.pattern) == (
        DateSource.FILENAME,
        datetime(2024, 6, 1),
        True,
        "whatsapp",
    )


def test_file_name_comes_before_the_modified_time() -> None:
    info = resolve_date(record("signal-2024-06-01-093000.jpg", mtime_ns=1), not_after=LATEST)
    assert (info.source, info.pattern, info.utc_offset) == (DateSource.FILENAME, "signal", None)


def test_modified_time_is_the_last_resort() -> None:
    mtime_ns = MOMENT_S * 10**9 + 123_456_789
    info = resolve_date(record("DSC_0001.jpg", mtime_ns=mtime_ns), not_after=LATEST)
    expected = datetime.fromtimestamp(MOMENT_S) + timedelta(microseconds=123_456)
    assert (info.source, info.local, info.date_only, info.pattern) == (
        DateSource.MODIFIED,
        expected,
        False,
        None,
    )
    assert info.instant == MOMENT + timedelta(microseconds=123_456)


@pytest.fixture
def three_hours_east(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """This computer in UTC+3 (POSIX rule syntax: the sign is reversed)."""
    monkeypatch.setenv("TZ", "XXX-3")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset exists on POSIX only")
@pytest.mark.usefixtures("three_hours_east")
def test_moments_are_shown_in_local_time() -> None:
    modified = resolve_date(record("a.jpg", mtime_ns=MOMENT_S * 10**9))
    assert (modified.local, modified.utc_offset) == (datetime(2024, 6, 1, 12, 30), 3 * H)
    named = resolve_date(record(f"{MOMENT_S}000.jpg"), not_after=LATEST)
    assert (named.local, named.utc_offset, named.source) == (
        datetime(2024, 6, 1, 12, 30),
        3 * H,
        DateSource.FILENAME,
    )


# --- offsets ---


@pytest.mark.parametrize(
    ("text", "offset"),
    [
        ("+02:00", 2 * H),
        ("-05:30", -(5 * H + timedelta(minutes=30))),
        ("+0545", 5 * H + timedelta(minutes=45)),
        (" +00:00 ", timedelta(0)),
        ("+14:00", 14 * H),
        ("+15:00", None),
        ("+02:60", None),
        ("2:00", None),
        ("", None),
        (None, None),
        (7200, None),
    ],
)
def test_parse_offset(text: object, offset: timedelta | None) -> None:
    assert parse_offset(text) == offset


def test_exif_offset_is_kept_and_the_time_used_as_written() -> None:
    meta = exif(datetime(2024, 6, 1, 11, 30), offset="+02:00")
    info = resolve_date(record("DSC_0001.jpg"), meta)
    assert (info.local, info.utc_offset) == (datetime(2024, 6, 1, 11, 30), 2 * H)
    assert info.instant == MOMENT


def test_exif_without_an_offset_is_camera_time() -> None:
    info = resolve_date(record("DSC_0001.jpg"), exif(datetime(2024, 6, 1, 11, 30)))
    assert (info.local, info.utc_offset, info.instant) == (datetime(2024, 6, 1, 11, 30), None, None)


def test_a_broken_offset_is_unknown() -> None:
    info = resolve_date(record("DSC_0001.jpg"), exif(datetime(2024, 6, 1), offset="+99:00"))
    assert info.utc_offset is None


# --- conflicts ---


def conflict_of(name: str, taken: datetime, offset: str | None = None) -> timedelta | None:
    info = resolve_date(record(name), exif(taken, offset=offset), not_after=LATEST)
    assert info.source is DateSource.EXIF and info.local == taken
    return None if info.conflict is None else info.conflict.difference


@pytest.mark.parametrize(
    ("taken", "difference"),
    [
        (datetime(2024, 6, 1, 9, 30), None),
        (datetime(2024, 6, 2, 9, 30), None),  # exactly a day: time zones
        (datetime(2024, 5, 31, 9, 30), None),
        (datetime(2024, 6, 2, 9, 31), D + timedelta(minutes=1)),
        (datetime(2024, 5, 31, 9, 29), -(D + timedelta(minutes=1))),
        (datetime(2023, 6, 1, 9, 30), -366 * D),
    ],
)
def test_exif_and_name_more_than_a_day_apart(taken: datetime, difference: timedelta | None) -> None:
    assert conflict_of("IMG_20240601_093000.jpg", taken) == difference


def test_a_conflict_says_what_the_name_said() -> None:
    meta = exif(datetime(2020, 1, 1))
    info = resolve_date(record("PXL_20240601_093000123.jpg"), meta, not_after=LATEST)
    assert info.conflict is not None
    assert (info.conflict.name_date, info.conflict.pattern, info.conflict.date_only) == (
        datetime(2024, 6, 1, 9, 30, 0, 123000),
        "pixel",
        False,
    )
    assert info.local == datetime(2020, 1, 1)  # EXIF is kept


@pytest.mark.parametrize(
    "taken",
    [
        datetime(2024, 5, 1, 12, 0),  # received a month later: expected
        datetime(2023, 6, 1, 12, 0),
        datetime(2024, 6, 1, 0, 0),
        datetime(2024, 6, 1, 23, 59),  # the same day
        datetime(2024, 6, 3, 0, 0),  # a day after the received day ended: time zones
    ],
)
def test_whatsapp_name_on_or_after_exif_is_expected(taken: datetime) -> None:
    assert conflict_of("IMG-20240601-WA0007.jpg", taken) is None


@pytest.mark.parametrize(
    ("taken", "difference"),
    [
        (datetime(2024, 6, 3, 0, 0, 1), D + timedelta(seconds=1)),
        (datetime(2024, 6, 10, 12, 0), 8 * D + 12 * H),
        (datetime(2025, 6, 1, 0, 0), 364 * D),
    ],
)
def test_whatsapp_name_before_exif_is_a_conflict(taken: datetime, difference: timedelta) -> None:
    assert conflict_of("IMG-20240601-WA0007.jpg", taken) == difference


def test_moments_are_compared_in_utc() -> None:
    # 21:30 at +12:00 is the moment in the name; as wall times they are 12 hours apart
    # at most, as moments they are equal.
    name = f"{MOMENT_S}000.jpg"
    assert conflict_of(name, datetime(2024, 6, 1, 21, 30), "+12:00") is None
    assert conflict_of(name, datetime(2024, 6, 2, 21, 31), "+12:00") == D + timedelta(minutes=1)


def test_no_conflict_without_a_name_date() -> None:
    assert conflict_of("DSC_0001.jpg", datetime(1999, 1, 1)) is None
