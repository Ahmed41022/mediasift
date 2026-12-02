"""A date written into any supported file-name pattern is read back exactly."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from mediasift.organize.dates import NAME_PATTERNS, NameDate, NamePattern, date_from_name
from tests.organize.helpers import LATEST

WALL_CLOCK = [p for p in NAME_PATTERNS if "{unix_ms}" not in p.example]
UNIX = [p for p in NAME_PATTERNS if "{unix_ms}" in p.example]
# What follows the date in real names: an extension, a copy number, an editor's mark.
ENDINGS = st.sampled_from(
    [".jpg", ".JPG", ".mp4", ".png", "", " (1).jpg", "~2.jpg", "_001.jpg", "-edited.jpeg"]
)


def expected_local(pattern: NamePattern, when: datetime) -> datetime:
    if pattern.date_only:
        return datetime(when.year, when.month, when.day)
    millis = when.microsecond // 1000 * 1000 if "{ms}" in pattern.example else 0
    return when.replace(microsecond=millis)


@given(
    pattern=st.sampled_from(WALL_CLOCK),
    when=st.datetimes(min_value=datetime(1990, 1, 1), max_value=LATEST - timedelta(days=1)),
    ending=ENDINGS,
)
def test_wall_clock_names_round_trip(pattern: NamePattern, when: datetime, ending: str) -> None:
    name = pattern.render(when) + ending
    assert date_from_name(name, not_after=LATEST) == NameDate(
        expected_local(pattern, when), None, pattern.date_only, pattern.name
    )


@given(
    pattern=st.sampled_from(UNIX),
    when=st.datetimes(
        min_value=datetime(2001, 9, 10), max_value=datetime(2025, 12, 1), timezones=st.just(UTC)
    ),
    ending=ENDINGS,
)
def test_unix_time_names_round_trip(pattern: NamePattern, when: datetime, ending: str) -> None:
    found = date_from_name(pattern.render(when) + ending, not_after=LATEST)
    assert found is not None and found.utc_offset is not None
    assert (found.pattern, found.date_only) == (pattern.name, False)
    moment = when.replace(microsecond=when.microsecond // 1000 * 1000, tzinfo=None)
    assert found.local - found.utc_offset == moment


def test_every_pattern_is_covered() -> None:
    assert len(WALL_CLOCK) + len(UNIX) == len(NAME_PATTERNS) and UNIX
