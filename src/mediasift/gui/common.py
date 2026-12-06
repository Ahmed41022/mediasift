"""Small helpers shared by the window's parts."""

from __future__ import annotations

import logging
from datetime import datetime

from mediasift.api import (
    BURST,
    EXACT,
    SIMILAR,
    JobCancelled,
    MediaSiftError,
    ReaderError,
    human_size,
)
from mediasift.gui.i18n import tr

__all__ = ["describe_error", "human_size", "kind_title", "reader_problem", "when"]

log = logging.getLogger(__name__)


def kind_title(kind: str) -> str:
    """The name people see for a kind of group."""
    titles = {
        EXACT: tr("Exact duplicates"),
        SIMILAR: tr("Similar pictures"),
        BURST: tr("Bursts"),
    }
    return titles.get(kind, kind)


def reader_problem(kind: str) -> str | None:
    """Why a file cannot be read, in the language in use, by the reader's short code.

    The readers say it in English for the log; the window says it in its own language.
    None for a code it does not know, so the reader's own words are shown then.
    """
    reasons = {
        "unsupported": tr("this kind of file cannot be read"),
        "unavailable": tr("an optional library that reads this kind of file is not installed"),
        "corrupt": tr("the file is damaged"),
        "truncated": tr("the file is incomplete"),
        "empty": tr("the file is empty"),
        "io": tr("the file could not be read from the disk"),
        "too_large": tr("the picture is too large to open"),
        "timeout": tr("reading the file took too long"),
    }
    return reasons.get(kind)


def describe_error(error: BaseException) -> str:
    """One line for people. Expected errors say what happened; others also go to the log."""
    if isinstance(error, JobCancelled):
        return tr("Stopped.")
    if isinstance(error, ReaderError):
        return reader_problem(error.kind) or str(error)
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
