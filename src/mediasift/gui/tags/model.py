"""The table of proposed fixes: one row for each tag of each file, with a tick of its own."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal

from mediasift.api import TagFix
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.tags.text import tag_title, why_fix_text

COLUMNS = 5
TAG, OLD, NEW, FILE, WHY = range(COLUMNS)

_Index = QModelIndex | QPersistentModelIndex


@dataclass(frozen=True, slots=True)
class Proposal:
    """One tag of one file: what it says, what it would say, and why."""

    file_id: int
    path: str
    name: str
    before: str
    after: str
    reason: str


def proposals(fixes: tuple[TagFix, ...]) -> list[Proposal]:
    return [
        Proposal(fix.file_id, str(fix.path), name, fix.before[name], after, fix.reasons[name])
        for fix in fixes
        for name, after in fix.changes.items()
    ]


def headings() -> tuple[str, ...]:
    return (tr("Tag"), tr("Old text"), tr("New text"), tr("File"), tr("Why"))


class FixModel(QAbstractTableModel):
    """The proposals, none ticked at the start: every change is the person's own choice."""

    ticks_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[Proposal] = []
        self._ticked: set[int] = set()

    def show(self, fixes: tuple[TagFix, ...]) -> None:
        self.beginResetModel()
        self.rows = proposals(fixes)
        self._ticked.clear()
        self.endResetModel()
        self.ticks_changed.emit()

    def tick_all(self, on: bool) -> None:
        self._ticked = set(range(len(self.rows))) if on else set()
        if self.rows:
            self.dataChanged.emit(
                self.index(0, TAG),
                self.index(len(self.rows) - 1, TAG),
                [int(Qt.ItemDataRole.CheckStateRole)],
            )
        self.ticks_changed.emit()

    def ticked(self) -> dict[int, dict[str, str | None]]:
        """The changes chosen, by file, as ``Library.fix_tags`` takes them."""
        chosen: dict[int, dict[str, str | None]] = {}
        for row in sorted(self._ticked):
            fix = self.rows[row]
            chosen.setdefault(fix.file_id, {})[fix.name] = fix.after
        return chosen

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008 - Qt's signature
        return 0 if parent.isValid() else len(self.rows)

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

    def flags(self, index: _Index) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.isValid() and index.column() == TAG:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self._text(self.rows[index.row()], index.column())
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == TAG:
            on = index.row() in self._ticked
            return Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        return None

    def setData(self, index: _Index, value: object, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.CheckStateRole or not index.isValid() or index.column() != TAG:
            return False
        if Qt.CheckState(value) == Qt.CheckState.Checked:
            self._ticked.add(index.row())
        else:
            self._ticked.discard(index.row())
        self.dataChanged.emit(index, index, [int(role)])
        self.ticks_changed.emit()
        return True

    @staticmethod
    def _text(fix: Proposal, column: int) -> str:
        if column == TAG:
            return tag_title(fix.name)
        if column == WHY:
            return why_fix_text(fix.reason, fix.before, fix.after)
        # In quotes, so that a space at an end shows; isolated, as a name can be in any script.
        texts = {OLD: f'"{fix.before}"', NEW: f'"{fix.after}"', FILE: fix.path}
        return isolate_in_rtl(texts[column])
