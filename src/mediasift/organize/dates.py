"""One trustworthy date per file, and where it came from.

Organizing by date needs a single date per file, and the person must be able to see why a
file landed where it did. :func:`resolve_date` takes the best source available:

``exif``
    The time the picture was taken, as the camera wrote it (``DateTimeOriginal`` first).
    It is the camera's local wall-clock time and is used exactly as written. When the camera
    also wrote ``OffsetTimeOriginal`` (kept in ``metadata.extra["utc_offset"]``), the offset
    is kept beside it, so the moment in UTC is known too. Date shifts apply to it.
``container``
    The creation time a video container carries (read from phase 6 on). Treated like EXIF:
    a naive time is local as written; a time with an offset keeps that offset. Shifts apply.
``filename``
    A date in the file name, as phones, cameras and messengers write it (see
    :data:`NAME_PATTERNS`). It is the device's local time; its offset is unknown, except for
    names holding Unix time, which is a moment and is shown in this computer's local time.
    WhatsApp names carry the day the file was received and no time: ``date_only``.
``modified``
    The file's modified time, the last resort. It is a moment in UTC, shown in this
    computer's local time with the offset that applied then. Copying files often resets it.

Every date is naive local time plus the UTC offset when one is known: naive, because the
folders people want ("2024/06") follow the wall clock where the picture was taken.

Shifts (``db.dates``) correct cameras whose clock was wrong. They only change EXIF and
container dates, which come from that clock; never file names or modified times. Several
matching shifts add up; a shift's time window is compared with the date before any shift.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from mediasift.core import paths
from mediasift.core.types import FileRecord, MediaMetadata
from mediasift.db._util import chunked
from mediasift.db.connection import Database
from mediasift.db.dates import DateShift, DateShiftsRepo, ShiftScope
from mediasift.db.metadata import MetadataRepo

MIN_NAME_YEAR = 1990
"""Older dates in a file name are taken for something else: digital files are younger."""

CONFLICT_LIMIT = timedelta(days=1)
"""EXIF and the file name may differ by this much (time zones) before it is a conflict."""

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_OFFSET = re.compile(r"([+-])(\d{2}):?(\d{2})")


class DateSource(StrEnum):
    """Where a date came from, best first. The module docstring says what each one means."""

    EXIF = "exif"
    CONTAINER = "container"
    FILENAME = "filename"
    MODIFIED = "modified"


# What readers write into ``MediaMetadata.taken_source``. Other values are not trusted as
# a time taken, since nothing says what they mean.
_METADATA_SOURCES = {"exif": DateSource.EXIF, "container": DateSource.CONTAINER}


# --------------------------------------------------------------------------- file names

# Tokens of the pattern table, each one a named group of fixed width.
_TOKENS = {
    "Y": r"(?P<Y>\d{4})",
    "m": r"(?P<m>\d{2})",
    "d": r"(?P<d>\d{2})",
    "H": r"(?P<H>\d{2})",
    "M": r"(?P<M>\d{2})",
    "S": r"(?P<S>\d{2})",
    "ms": r"(?P<ms>\d{3})",
    "unix_ms": r"(?P<unix_ms>\d{13})",
}
_TOKEN = re.compile(r"\{(" + "|".join(_TOKENS) + r")\}")


@dataclass(frozen=True, slots=True)
class NamePattern:
    """One way of writing a date into a file name.

    ``regex`` is a regular expression with ``{Y}``, ``{m}``, ``{d}``, ``{H}``, ``{M}``,
    ``{S}``, ``{ms}`` or ``{unix_ms}`` tokens; it must match at the start of the name and is
    not case-sensitive. A digit right after the match rejects it, so a longer number is
    never cut short into a date. ``example`` is the same name with tokens and no regex: it
    documents the pattern and lets the tests write names for any date.
    """

    name: str
    regex: str
    example: str
    date_only: bool = False
    compiled: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        body = _TOKEN.sub(lambda m: _TOKENS[m[1]], self.regex)
        object.__setattr__(self, "compiled", re.compile(body + r"(?![0-9])", re.IGNORECASE))

    def render(self, when: datetime) -> str:
        """``example`` filled in with ``when`` (aware for ``{unix_ms}``)."""
        values = {
            "Y": f"{when.year:04d}",
            "m": f"{when.month:02d}",
            "d": f"{when.day:02d}",
            "H": f"{when.hour:02d}",
            "M": f"{when.minute:02d}",
            "S": f"{when.second:02d}",
            "ms": f"{when.microsecond // 1000:03d}",
        }
        if "{unix_ms}" in self.example:
            values["unix_ms"] = str((when - _EPOCH) // timedelta(milliseconds=1))
        return _TOKEN.sub(lambda m: values[m[1]], self.example)


NAME_PATTERNS: tuple[NamePattern, ...] = (
    NamePattern(
        "whatsapp",
        r"(?:IMG|VID|AUD|PTT|STK|DOC)-{Y}{m}{d}-WA\d{4,}",
        "IMG-{Y}{m}{d}-WA0007",
        date_only=True,
    ),
    NamePattern("pixel", r"PXL_{Y}{m}{d}_{H}{M}{S}{ms}", "PXL_{Y}{m}{d}_{H}{M}{S}{ms}"),
    NamePattern(
        "android camera",
        r"(?:IMG|VID|PANO|MVIMG)_{Y}{m}{d}_{H}{M}{S}(?:{ms})?",
        "IMG_{Y}{m}{d}_{H}{M}{S}",
    ),
    NamePattern(
        "android screenshot",
        r"Screenshot_{Y}-{m}-{d}-{H}-{M}-{S}",
        "Screenshot_{Y}-{m}-{d}-{H}-{M}-{S}",
    ),
    NamePattern(
        "older android screenshot",
        r"Screenshot_{Y}{m}{d}-{H}{M}{S}",
        "Screenshot_{Y}{m}{d}-{H}{M}{S}",
    ),
    NamePattern(
        "windows screenshot",
        r"Screenshot {Y}-{m}-{d} {H}{M}{S}",
        "Screenshot {Y}-{m}-{d} {H}{M}{S}",
    ),
    NamePattern("camera upload", r"{Y}-{m}-{d} {H}\.{M}\.{S}", "{Y}-{m}-{d} {H}.{M}.{S}"),
    NamePattern("signal", r"signal-{Y}-{m}-{d}-{H}{M}{S}", "signal-{Y}-{m}-{d}-{H}{M}{S}"),
    NamePattern("date and time", r"{Y}{m}{d}_{H}{M}{S}", "{Y}{m}{d}_{H}{M}{S}"),
    NamePattern("unix milliseconds", r"{unix_ms}", "{unix_ms}"),
)
"""Known file-name dates, tried in order. Add a pattern here to teach MediaSift a new one."""


@dataclass(frozen=True, slots=True)
class NameDate:
    """A date read from a file name."""

    local: datetime
    utc_offset: timedelta | None
    date_only: bool
    pattern: str


def date_from_name(name: str, *, not_after: datetime | None = None) -> NameDate | None:
    """The date in a file name, or None.

    Impossible dates (month 13, 31 February), years before :data:`MIN_NAME_YEAR` and dates
    after ``not_after`` (local; by default a day from now) are not dates.
    """
    latest = not_after if not_after is not None else datetime.now() + timedelta(days=1)
    for pattern in NAME_PATTERNS:
        match = pattern.compiled.match(name)
        found = None if match is None else _name_date(match, pattern)
        if found is not None and found.local.year >= MIN_NAME_YEAR and found.local <= latest:
            return found
    return None


def _name_date(match: re.Match[str], pattern: NamePattern) -> NameDate | None:
    groups = match.groupdict()
    if groups.get("unix_ms") is not None:
        instant = _EPOCH + timedelta(milliseconds=int(groups["unix_ms"]))
        local, offset = local_time(instant)
        return NameDate(local, offset, False, pattern.name)
    try:
        local = datetime(
            int(groups["Y"]),
            int(groups["m"]),
            int(groups["d"]),
            int(groups.get("H") or 0),
            int(groups.get("M") or 0),
            int(groups.get("S") or 0),
            int(groups.get("ms") or 0) * 1000,
        )
    except ValueError:
        return None
    return NameDate(local, None, pattern.date_only, pattern.name)


# --------------------------------------------------------------------------- results


@dataclass(frozen=True, slots=True)
class DateConflict:
    """The file name says something else than EXIF: EXIF is kept, the name is shown."""

    name_date: datetime
    date_only: bool
    pattern: str
    difference: timedelta
    """EXIF minus the name's date (for a date-only name, minus the end of that day)."""


@dataclass(frozen=True, slots=True)
class DateInfo:
    """The date the organizer uses for a file, and how it was found.

    ``local`` is naive local time; ``utc_offset`` is set only when known. ``shift_seconds``
    and ``shift_ids`` say which stored shifts moved it, and by how much in total.
    """

    local: datetime
    utc_offset: timedelta | None
    source: DateSource
    date_only: bool = False
    pattern: str | None = None
    shift_seconds: int = 0
    shift_ids: tuple[int, ...] = ()
    conflict: DateConflict | None = None

    @property
    def shifted(self) -> bool:
        """True when stored shifts changed the date."""
        return bool(self.shift_ids)

    @property
    def unshifted(self) -> datetime:
        """The date before the shifts, as the source gave it."""
        return self.local - timedelta(seconds=self.shift_seconds)

    @property
    def instant(self) -> datetime | None:
        """The moment in UTC, when the offset is known and the moment is in the calendar."""
        if self.utc_offset is None:
            return None
        try:
            return (self.local - self.utc_offset).replace(tzinfo=UTC)
        except OverflowError:
            return None


# --------------------------------------------------------------------------- resolving


def resolve_date(
    file: FileRecord,
    metadata: MediaMetadata | None = None,
    shifts: Sequence[DateShift] = (),
    *,
    not_after: datetime | None = None,
) -> DateInfo:
    """The date of ``file`` from the best source available (see the module docstring).

    ``metadata`` is what the readers stored for the file; ``shifts`` are the stored date
    shifts (all of them: the ones that cover the file are picked here). ``not_after``
    bounds dates in file names, by default a day from now.
    """
    name_date = date_from_name(file.rel_path.name, not_after=not_after)
    taken = _metadata_date(metadata)
    if taken is not None:
        return _from_metadata(file, metadata, taken, shifts, name_date)
    if name_date is not None:
        return DateInfo(
            name_date.local,
            name_date.utc_offset,
            DateSource.FILENAME,
            date_only=name_date.date_only,
            pattern=name_date.pattern,
        )
    local, offset = local_time(_EPOCH + timedelta(microseconds=file.signature.mtime_ns // 1000))
    return DateInfo(local, offset, DateSource.MODIFIED)


def resolve_dates(
    db: Database, files: Iterable[FileRecord], *, not_after: datetime | None = None
) -> Iterator[tuple[FileRecord, DateInfo]]:
    """Dates of many files, lazily, in the order given.

    The shifts are read once and metadata in chunks, so a library of any size costs a few
    hundred queries, not one per file, and memory stays flat.
    """
    shifts = DateShiftsRepo(db).list()
    known = MetadataRepo(db)
    latest = not_after if not_after is not None else datetime.now() + timedelta(days=1)
    for chunk in chunked(files):
        metadata = known.get_many(file.id for file in chunk)
        for file in chunk:
            yield file, resolve_date(file, metadata.get(file.id), shifts, not_after=latest)


def local_time(instant: datetime) -> tuple[datetime, timedelta]:
    """A moment as this computer's naive local time, and the offset that applied then.

    Where the system cannot convert it (Windows refuses times before 1970), UTC is used.
    """
    try:
        aware = instant.astimezone()
    except (OverflowError, OSError, ValueError):
        aware = instant.astimezone(UTC)
    return aware.replace(tzinfo=None), aware.utcoffset() or timedelta(0)


@dataclass(frozen=True, slots=True)
class _Taken:
    local: datetime
    utc_offset: timedelta | None
    source: DateSource


def _metadata_date(metadata: MediaMetadata | None) -> _Taken | None:
    if metadata is None or metadata.taken_at is None:
        return None
    source = _METADATA_SOURCES.get((metadata.taken_source or "").lower())
    if source is None:
        return None
    taken = metadata.taken_at
    if taken.tzinfo is not None:
        return _Taken(taken.replace(tzinfo=None), taken.utcoffset(), source)
    return _Taken(taken, parse_offset(metadata.extra.get("utc_offset")), source)


def parse_offset(value: object) -> timedelta | None:
    """An offset such as ``+02:00`` (EXIF ``OffsetTime``), or None when it is not one."""
    match = _OFFSET.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        return None
    sign, hours, minutes = match.groups()
    if int(hours) > 14 or int(minutes) > 59:
        return None
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    return -offset if sign == "-" else offset


def _from_metadata(
    file: FileRecord,
    metadata: MediaMetadata | None,
    taken: _Taken,
    shifts: Sequence[DateShift],
    name_date: NameDate | None,
) -> DateInfo:
    covering = [s for s in shifts if shift_covers(s, file, metadata, taken.local)]
    seconds = sum(s.seconds for s in covering)
    try:
        local = taken.local + timedelta(seconds=seconds)
    except OverflowError:  # a shift that leaves the calendar cannot be meant
        local, covering, seconds = taken.local, [], 0
    return DateInfo(
        local,
        taken.utc_offset,
        taken.source,
        shift_seconds=seconds,
        shift_ids=tuple(s.id for s in covering),
        conflict=_conflict(local, taken.utc_offset, name_date),
    )


def shift_covers(
    shift: DateShift, file: FileRecord, metadata: MediaMetadata | None, taken: datetime
) -> bool:
    """True when ``shift`` applies to ``file``, whose unshifted EXIF date is ``taken``."""
    if shift.taken_from is not None and taken < shift.taken_from:
        return False
    if shift.taken_until is not None and taken >= shift.taken_until:
        return False
    if shift.scope is ShiftScope.CAMERA:
        return metadata is not None and (
            _same_text(shift.camera_make, metadata.camera_make)
            and _same_text(shift.camera_model, metadata.camera_model)
        )
    if shift.root_id != file.root_id:
        return False
    if shift.scope is ShiftScope.ROOT:
        return True
    if shift.folder_key is None:
        return False
    key = paths.path_key(file.rel_path, case_sensitive=shift.case_sensitive)
    return key.startswith(shift.folder_key + b"/")


def _same_text(stored: str | None, read: str | None) -> bool:
    """Camera names compared without case or spacing differences; missing means empty."""

    def norm(text: str | None) -> str:
        return " ".join((text or "").split()).casefold()

    return norm(stored) == norm(read)


def _conflict(
    taken: datetime, offset: timedelta | None, name_date: NameDate | None
) -> DateConflict | None:
    """A file name more than a day away from EXIF, except a WhatsApp day after it.

    WhatsApp names carry the day the file was received, which is on or after the day it
    was taken: a later name is expected. One more than a day before EXIF is a conflict.
    """
    if name_date is None:
        return None
    name = name_date.local
    if offset is not None and name_date.utc_offset is not None:
        # Both are moments: compare them in UTC, not in two different zones.
        taken, name = taken - offset, name - name_date.utc_offset
    if name_date.date_only:
        difference = taken - (name + timedelta(days=1))
        if difference <= CONFLICT_LIMIT:
            return None
    else:
        difference = taken - name
        if abs(difference) <= CONFLICT_LIMIT:
            return None
    return DateConflict(name_date.local, name_date.date_only, name_date.pattern, difference)
