"""The table under the pictures: one row per field, one column per file, differences marked.

The facts of a member come first from the group itself (name, folder, size, modified, type)
and are completed by ``Library.file_details`` when that answer arrives, so the table is
never empty while the worker reads.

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

from mediasift.api import FileDetails, MemberInfo
from mediasift.gui.common import human_size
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


def facts_of_member(member: MemberInfo) -> Facts:
    return Facts(member.path, member.size, member.mtime, member.media_type)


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
    return (human_size(f.size), f.size, tr("{count} bytes", count=f"{f.size:,}"))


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


def compare_rows(facts: Sequence[Facts]) -> tuple[Row, ...]:
    rows = []
    for field, label, show in FIELDS:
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
