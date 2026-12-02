"""Small helpers of the window."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from mediasift.gui.common import when


def test_stored_utc_times_show_in_local_time() -> None:
    stored = datetime(2026, 12, 2, 7, 35, tzinfo=UTC)
    local = stored.astimezone()
    assert when(stored.isoformat(timespec="milliseconds")) == local.strftime("%Y-%m-%d %H:%M")
    assert when(stored) == local.strftime("%Y-%m-%d %H:%M")
    other = datetime(2026, 12, 2, 9, 35, tzinfo=timezone(timedelta(hours=2)))
    assert when(other) == when(stored)  # the same moment, whatever offset it was written with


def test_times_without_an_offset_and_odd_values() -> None:
    assert when(datetime(2024, 6, 1, 9, 0)) == "2024-06-01 09:00"  # a camera's clock, as written
    assert when("2024-06-01T09:00:00") == "2024-06-01 09:00"
    assert when(None) == "—"
    assert when("not a time") == "not a time"
