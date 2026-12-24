"""The table under the pictures: one row per field, one column per file, differences marked.

The facts of a member come first from the group itself (name, folder, size, modified, type,
and a video's length) and are completed by ``Library.file_details`` when that answer
arrives, so the table is never empty while the worker reads. Pictures and videos have their
own rows (``FIELDS`` and ``VIDEO_FIELDS``), and so have sound files (``AUDIO_FIELDS``).

A cell is marked when it is not the value most members share; when no value is shared by
more members than any other (two files that disagree, say), every cell of the row is marked.
Marks are bold text with a sign in front and a tooltip, so they do not rely on colour.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from mediasift.api import CompanionInfo, FileDetails, MemberInfo, bitrate_text, codec_text
from mediasift.gui.common import clock, human_size
from mediasift.gui.i18n import isolate_in_rtl, tr

UNKNOWN = "—"
DIFFERS_SIGN = "≠"
DIFFERS_ROLE = int(Qt.ItemDataRole.UserRole)


@dataclass(frozen=True, slots=True)
class Facts:
    """What the table knows about one file. None is unknown."""

    path: Path
    size: int
    mtime: datetime
    media_type: str
    width: int | None = None
    height: int | None = None
    taken_at: datetime | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    gps: tuple[float, float] | None = None
    codec: str | None = None
    duration: float | None = None
    fps: float | None = None
    audio_codec: str | None = None
    has_details: bool = False  # read from the library, so a missing sound codec means none
    bitrate: int | None = None
    rotation: int | None = None
    companions: tuple[CompanionInfo, ...] = ()
    artist: str | None = None
    album: str | None = None
    title: str | None = None
    track: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    lossless: bool | None = None
    has_cover: bool | None = None


def facts_of_member(member: MemberInfo) -> Facts:
    return Facts(
        member.path,
        member.size,
        member.mtime,
        member.media_type,
        width=member.width,
        height=member.height,
        codec=member.video_codec,
        duration=member.duration,
        fps=member.fps,
        audio_codec=member.audio_codec,
        bitrate=member.bitrate,
        artist=member.artist,
        album=member.album,
        title=member.title,
        track=member.track,
        sample_rate=member.sample_rate,
        channels=member.channels,
        lossless=member.lossless,
        has_cover=member.has_cover,
    )


def facts_of_details(details: FileDetails) -> Facts:
    has_gps = details.gps_lat is not None and details.gps_lon is not None
    return Facts(
        path=details.path,
        size=details.size,
        mtime=details.mtime,
        media_type=details.media_type,
        width=details.width,
        height=details.height,
        taken_at=details.taken_at,
        camera_make=details.camera_make,
        camera_model=details.camera_model,
        gps=(details.gps_lat or 0.0, details.gps_lon or 0.0) if has_gps else None,
        codec=details.codec,
        duration=details.duration,
        fps=details.fps,
        audio_codec=details.audio_codec,
        has_details=True,
        bitrate=details.bitrate,
        rotation=details.rotation,
        companions=details.companions,
        artist=details.artist,
        album=details.album,
        title=details.title,
        track=details.track,
        sample_rate=details.sample_rate,
        channels=details.channels,
        lossless=details.lossless,
        has_cover=details.has_cover,
    )


@dataclass(frozen=True, slots=True)
class Cell:
    text: str
    differs: bool
    tooltip: str = ""


@dataclass(frozen=True, slots=True)
class Row:
    field: str  # a stable name, for tests and for 4.4
    label: str
    cells: tuple[Cell, ...]

    @property
    def differs(self) -> bool:
        return any(cell.differs for cell in self.cells)


# A field turns facts into (text shown, value compared, tooltip).
Shown = tuple[str, Hashable, str]


def _name(f: Facts) -> Shown:
    return (f.path.name, f.path.name, str(f.path))


def _folder(f: Facts) -> Shown:
    return (str(f.path.parent), str(f.path.parent), str(f.path.parent))


def _size(f: Facts) -> Shown:
    return (human_size(f.size), f.size, tr("{count} {count:byte|bytes}", count=f"{f.size:,}"))


def _time_text(value: datetime | None, *, local: bool) -> str:
    if value is None:
        return UNKNOWN
    if local and value.tzinfo is not None:
        value = value.astimezone()
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _modified(f: Facts) -> Shown:
    text = _time_text(f.mtime, local=True)
    return (text, text, "")


def _taken(f: Facts) -> Shown:
    # Camera clocks have no time zone as a rule: shown as written, never converted.
    text = _time_text(f.taken_at, local=False)
    return (text, None if f.taken_at is None else text, "")


def _dimensions(f: Facts) -> Shown:
    if f.width is None or f.height is None:
        return (UNKNOWN, None, "")
    return (tr("{width} × {height}", width=f.width, height=f.height), (f.width, f.height), "")


def camera_text(make: str | None, model: str | None) -> str | None:
    """Make and model as one name, without saying the make twice ("Canon Canon EOS R5")."""
    make, model = (make or "").strip(), (model or "").strip()
    if model and make and model.casefold().startswith(make.casefold()):
        return model
    return " ".join(part for part in (make, model) if part) or None


def _camera(f: Facts) -> Shown:
    text = camera_text(f.camera_make, f.camera_model)
    return (text or UNKNOWN, text, "")


def _gps(f: Facts) -> Shown:
    if f.gps is None:
        return (UNKNOWN, None, "")
    text = f"{f.gps[0]:.5f}, {f.gps[1]:.5f}"  # about a metre: closer is the same place
    return (text, text, "")


def _codec(f: Facts) -> Shown:
    return (f.codec or UNKNOWN, f.codec, "")


def _duration(f: Facts) -> Shown:
    if f.duration is None:
        return (UNKNOWN, None, "")
    # Compared to the tenth of a second: copies a few frames apart are trimmed copies.
    return (
        clock(f.duration),
        round(f.duration, 1),
        tr("{seconds} {seconds:second|seconds}", seconds=f"{f.duration:.2f}"),
    )


def _fps(f: Facts) -> Shown:
    if f.fps is None:
        return (UNKNOWN, None, "")
    text = f"{f.fps:.3f}".rstrip("0").rstrip(".")
    return (tr("{fps} {fps:frame|frames} a second", fps=text), text, "")


def _audio_codec(f: Facts) -> Shown:
    if f.audio_codec is not None:
        return (f.audio_codec, f.audio_codec, "")
    if f.has_details and f.media_type == "video":
        return (tr("no sound"), "", "")
    return (UNKNOWN, None, "")


def _bitrate(f: Facts) -> Shown:
    if f.bitrate is None:
        return (UNKNOWN, None, "")
    return (
        bitrate_text(f.bitrate),
        f.bitrate,
        tr("{count} {count:bit|bits} a second", count=f"{f.bitrate:,}"),
    )


def _rotation(f: Facts) -> Shown:
    if f.rotation is None:
        return (UNKNOWN, None, "")
    if f.rotation == 0:
        return (tr("none"), 0, "")
    return (tr("turned {degrees}° clockwise", degrees=f.rotation), f.rotation, "")


def companion_text(companion: CompanionInfo) -> str:
    """The other file of a phone pair, seen from this one: "Live Photo with IMG_0042.HEIC"."""
    name = companion.path.name
    if companion.kind == "live_photo":
        return tr("Live Photo with {name}", name=name)
    if companion.role == "original":
        return tr("edited copy of {name}", name=name)
    return tr("original of {name}", name=name)


def _companions(f: Facts) -> Shown:
    """Whose companions they are differs from file to file by nature; what is compared is
    whether a file has any, as a Live Photo's movie is not an ordinary copy."""
    if not f.companions:
        return (tr("none") if f.has_details else UNKNOWN, 0 if f.has_details else None, "")
    texts = [companion_text(c) for c in f.companions]
    paths = "\n".join(str(c.path) for c in f.companions)
    return ("; ".join(texts), len(f.companions), paths)


def _tag(text: str | None) -> Shown:
    return (text or UNKNOWN, text, "")


def _sound_format(f: Facts) -> Shown:
    if f.audio_codec is None:
        return (UNKNOWN, None, "")
    return (codec_text(f.audio_codec), f.audio_codec, "")


def _sample_rate(f: Facts) -> Shown:
    if f.sample_rate is None:
        return (UNKNOWN, None, "")
    text = f"{f.sample_rate / 1000:g} kHz"
    return (text, f.sample_rate, "")


def _channels(f: Facts) -> Shown:
    if f.channels is None:
        return (UNKNOWN, None, "")
    names = {1: tr("mono"), 2: tr("stereo")}
    return (names.get(f.channels, str(f.channels)), f.channels, "")


def _yes_no(value: bool | None) -> Shown:
    if value is None:
        return (UNKNOWN, None, "")
    return (tr("yes") if value else tr("no"), value, "")


def _type(f: Facts) -> Shown:
    names = {"image": tr("Picture"), "video": tr("Video"), "audio": tr("Sound")}
    return (names.get(f.media_type, f.media_type), f.media_type, "")


FIELDS: tuple[tuple[str, Callable[[], str], Callable[[Facts], Shown]], ...] = (
    ("name", lambda: tr("Name"), _name),
    ("folder", lambda: tr("Folder"), _folder),
    ("size", lambda: tr("Size"), _size),
    ("modified", lambda: tr("Modified"), _modified),
    ("dimensions", lambda: tr("Dimensions"), _dimensions),
    ("taken", lambda: tr("Taken"), _taken),
    ("camera", lambda: tr("Camera"), _camera),
    ("gps", lambda: tr("GPS"), _gps),
    ("codec", lambda: tr("Codec"), _codec),
    ("type", lambda: tr("Type"), _type),
)

VIDEO_FIELDS: tuple[tuple[str, Callable[[], str], Callable[[Facts], Shown]], ...] = (
    ("name", lambda: tr("Name"), _name),
    ("folder", lambda: tr("Folder"), _folder),
    ("size", lambda: tr("Size"), _size),
    ("duration", lambda: tr("Length"), _duration),
    ("dimensions", lambda: tr("Dimensions"), _dimensions),
    ("fps", lambda: tr("Frame rate"), _fps),
    ("codec", lambda: tr("Video codec"), _codec),
    ("audio_codec", lambda: tr("Sound codec"), _audio_codec),
    ("bitrate", lambda: tr("Bit rate"), _bitrate),
    ("rotation", lambda: tr("Rotation"), _rotation),
    ("companions", lambda: tr("Goes with"), _companions),
    ("modified", lambda: tr("Modified"), _modified),
    ("taken", lambda: tr("Taken"), _taken),
)


AUDIO_FIELDS: tuple[tuple[str, Callable[[], str], Callable[[Facts], Shown]], ...] = (
    ("name", lambda: tr("Name"), _name),
    ("folder", lambda: tr("Folder"), _folder),
    ("size", lambda: tr("Size"), _size),
    ("duration", lambda: tr("Length"), _duration),
    ("audio_codec", lambda: tr("Format"), _sound_format),
    ("bitrate", lambda: tr("Bit rate"), _bitrate),
    ("lossless", lambda: tr("Lossless"), lambda f: _yes_no(f.lossless)),
    ("sample_rate", lambda: tr("Sample rate"), _sample_rate),
    ("channels", lambda: tr("Channels"), _channels),
    ("artist", lambda: tr("Artist"), lambda f: _tag(f.artist)),
    ("title", lambda: tr("Title"), lambda f: _tag(f.title)),
    ("album", lambda: tr("Album"), lambda f: _tag(f.album)),
    ("track", lambda: tr("Track"), lambda f: _tag(f.track)),
    ("cover", lambda: tr("Cover"), lambda f: _yes_no(f.has_cover)),
    ("modified", lambda: tr("Modified"), _modified),
)


def differing(values: Sequence[Hashable]) -> tuple[bool, ...]:
    """Which values to mark: those that are not the one value most members share."""
    counts = Counter(values)
    if len(counts) <= 1:
        return tuple(False for _ in values)
    ranked = counts.most_common()
    if ranked[0][1] == ranked[1][1]:
        return tuple(True for _ in values)  # no value is the usual one: all disagree
    usual = ranked[0][0]
    return tuple(value != usual for value in values)


def compare_rows(
    facts: Sequence[Facts],
    fields: Sequence[tuple[str, Callable[[], str], Callable[[Facts], Shown]]] = FIELDS,
) -> tuple[Row, ...]:
    rows = []
    for field, label, show in fields:
        shown = [show(f) for f in facts]
        marks = differing([value for _, value, _ in shown])
        cells = tuple(
            Cell(text, mark, tip) for (text, _, tip), mark in zip(shown, marks, strict=True)
        )
        rows.append(Row(field, label(), cells))
    return tuple(rows)


class DetailsTable(QTableWidget):
    """The rows of ``compare_rows`` as a read-only table."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("compareDetails")
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)  # folders differ at their ends
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.rows: tuple[Row, ...] = ()

    def show_rows(self, titles: Sequence[str], rows: Sequence[Row]) -> None:
        self.rows = tuple(rows)
        self.clear()
        self.setColumnCount(len(titles))
        self.setRowCount(len(rows))
        self.setHorizontalHeaderLabels([isolate_in_rtl(title) for title in titles])
        self.setVerticalHeaderLabels([self._label(row) for row in rows])
        for r, row in enumerate(rows):
            for c, cell in enumerate(row.cells):
                self.setItem(r, c, self._item(cell))

    def cell(self, field: str, column: int) -> QTableWidgetItem | None:
        """The item of ``field`` for the member in ``column`` (tests and keyboard review)."""
        for r, row in enumerate(self.rows):
            if row.field == field:
                return self.item(r, column)
        return None

    @staticmethod
    def _label(row: Row) -> str:
        return f"{DIFFERS_SIGN} {row.label}" if row.differs else row.label

    @staticmethod
    def _item(cell: Cell) -> QTableWidgetItem:
        # Values are names, paths, sizes and times: kept whole in a right-to-left layout.
        text = isolate_in_rtl(cell.text)
        item = QTableWidgetItem(f"{DIFFERS_SIGN} {text}" if cell.differs else text)
        tips = [isolate_in_rtl(cell.tooltip)] if cell.tooltip else []
        if cell.differs:
            font = QFont(item.font())
            font.setBold(True)
            item.setFont(font)
            tips.append(tr("Differs from the other files."))
        item.setToolTip("\n".join(tips))
        item.setData(DIFFERS_ROLE, cell.differs)
        return item
