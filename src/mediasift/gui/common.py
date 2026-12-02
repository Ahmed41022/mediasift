"""Small helpers shared by the window's parts."""

from __future__ import annotations

import logging
from datetime import datetime

from mediasift.api import BURST, EXACT, SIMILAR, JobCancelled, MediaSiftError, human_size
from mediasift.gui.i18n import tr

__all__ = ["describe_error", "human_size", "kind_title", "when"]

log = logging.getLogger(__name__)


def kind_title(kind: str) -> str:
    """The name people see for a kind of group."""
    titles = {
        EXACT: tr("Exact duplicates"),
        SIMILAR: tr("Similar pictures"),
        BURST: tr("Bursts"),
    }
    return titles.get(kind, kind)


def describe_error(error: BaseException) -> str:
    """One line for people. Expected errors say what happened; others also go to the log."""
    if isinstance(error, JobCancelled):
        return tr("Stopped.")
    if isinstance(error, MediaSiftError):
        return str(error)
    log.error("unexpected error in the window", exc_info=error)
    return tr("Unexpected error: {error}", error=error)


def when(value: str | datetime | None) -> str:
    """A time stamp as people read it, in local time, or a dash.

    The library stores its own times in UTC with the offset, so they are turned into this
    computer's local time. A time without an offset (a camera's clock) is shown as written.
    """
    if value is None:
        return "—"
    moment = value
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return value
    assert isinstance(moment, datetime)
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.strftime("%Y-%m-%d %H:%M")
