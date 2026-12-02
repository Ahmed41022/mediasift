"""The table of moves the preview shows.

A plan can hold a hundred thousand files. The plan comes back from the worker as a whole, but
the table holds at most ``MAX_ROWS`` of it and builds the text of a cell only when the view
asks, so showing it costs nothing noticeable and the window stays responsive.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QFont

from mediasift.api import OrganizeFile
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.organize.text import date_text, notes_of, source_title

MAX_ROWS = 3000
COLUMNS = 5
SOURCE, DESTINATION, DATE, DATE_SOURCE, NOTES = range(COLUMNS)

_Index = QModelIndex | QPersistentModelIndex


def headings() -> tuple[str, ...]:
    return (tr("Source"), tr("Destination"), tr("Date"), tr("Date from"), tr("Notes"))


class PlanModel(QAbstractTableModel):
    """The first ``limit`` (``MAX_ROWS``) moves of a plan, one row each."""

    def __init__(self) -> None:
        super().__init__()
        self._files: tuple[OrganizeFile, ...] = ()
        self.limit = MAX_ROWS

    def set_files(self, files: tuple[OrganizeFile, ...]) -> None:
        """Show the first ``limit`` of ``files`` (the caller says how many are left out)."""
        self.beginResetModel()
        self._files = files[: self.limit]
        self.endResetModel()

    def file_at(self, row: int) -> OrganizeFile | None:
        return self._files[row] if 0 <= row < len(self._files) else None

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008 - Qt's signature
        return 0 if parent.isValid() else len(self._files)

    def columnCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else COLUMNS

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if role != Qt.ItemDataRole.DisplayRole or orientation != Qt.Orientation.Horizontal:
            return None
        return headings()[section] if 0 <= section < COLUMNS else None

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        file = self.file_at(index.row()) if index.isValid() else None
        if file is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return isolate_in_rtl(self._text(file, index.column()))
        if role == Qt.ItemDataRole.ToolTipRole:
            return isolate_in_rtl(self._tooltip(file, index.column()))
        if role == Qt.ItemDataRole.FontRole and notes_of(file):
            font = QFont()
            font.setBold(True)  # a row with a note stands out in weight as well as in words
            return font
        return None

    @staticmethod
    def _text(file: OrganizeFile, column: int) -> str:
        if column == SOURCE:
            return str(file.path)
        if column == DESTINATION:
            return str(file.destination)
        if column == DATE:
            return date_text(file)
        if column == DATE_SOURCE:
            return source_title(file.date_source)
        return "; ".join(notes_of(file))

    @classmethod
    def _tooltip(cls, file: OrganizeFile, column: int) -> str:
        if column == NOTES:
            return "\n".join(notes_of(file))
        return cls._text(file, column)
