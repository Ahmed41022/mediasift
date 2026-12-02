"""The table of copies the preview shows.

Like the Organize table: it holds at most ``MAX_ROWS`` of the plan and builds the text of a
cell only when the view asks, so a card with a hundred thousand files costs nothing to show.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QFont

from mediasift.api import ImportFile
from mediasift.gui.i18n import isolate_in_rtl
from mediasift.gui.importing.text import date_text, notes_of
from mediasift.gui.organize.model import (
    COLUMNS,
    DATE,
    DATE_SOURCE,
    DESTINATION,
    MAX_ROWS,
    SOURCE,
    headings,
)
from mediasift.gui.organize.text import source_title

_Index = QModelIndex | QPersistentModelIndex


class ImportModel(QAbstractTableModel):
    """The first ``limit`` (``MAX_ROWS``) copies of a plan, one row each."""

    def __init__(self) -> None:
        super().__init__()
        self._files: tuple[ImportFile, ...] = ()
        self.limit = MAX_ROWS

    def set_files(self, files: tuple[ImportFile, ...]) -> None:
        """Show the first ``limit`` of ``files`` (the caller says how many are left out)."""
        self.beginResetModel()
        self._files = files[: self.limit]
        self.endResetModel()

    def file_at(self, row: int) -> ImportFile | None:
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
    def _text(file: ImportFile, column: int) -> str:
        if column == SOURCE:
            return str(file.source)
        if column == DESTINATION:
            return str(file.destination)
        if column == DATE:
            return date_text(file)
        if column == DATE_SOURCE:
            return source_title(file.date_source)
        return "; ".join(notes_of(file))

    @classmethod
    def _tooltip(cls, file: ImportFile, column: int) -> str:
        if column == COLUMNS - 1:
            return "\n".join(notes_of(file))
        return cls._text(file, column)
