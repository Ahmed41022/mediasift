"""The list of groups of one kind.

Placeholder from 4.1 with the contract later tasks keep: ``GroupsPage(worker, kind)``,
``refresh()``, and the ``group_selected`` signal carrying an ``api.GroupInfo`` or None.
Task 4.2 replaces the inside with paged models and thumbnails.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from mediasift.api import GroupInfo, GroupPage, JobContext, Library
from mediasift.gui.common import human_size
from mediasift.gui.i18n import tr
from mediasift.gui.worker import LibraryWorker

FIRST_PAGE = 200


class GroupsPage(QWidget):
    """Groups of ``kind``, the ones that free most first."""

    group_selected = Signal(object)  # GroupInfo or None

    def __init__(self, worker: LibraryWorker, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(f"groups_{kind}")
        self._worker = worker
        self.kind = kind
        self.list = QListWidget()
        self.list.setObjectName("groupList")
        self.list.currentItemChanged.connect(self._selected)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list)

    def refresh(self) -> None:
        kind = self.kind

        def work(library: Library, _job: JobContext) -> GroupPage:
            return library.list_groups(kind, limit=FIRST_PAGE)

        self._worker.submit(tr("Reading groups"), work, on_done=self._show, quiet=True)

    def _show(self, page: object) -> None:
        if not isinstance(page, GroupPage):
            return
        self.list.clear()
        for group in page.groups:
            text = tr(
                "{count} files, {size} to free",
                count=len(group.members),
                size=human_size(group.reclaimable_bytes),
            )
            item = QListWidgetItem(text)
            item.setData(256, group)  # Qt.UserRole
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.group_selected.emit(None)

    def _selected(self, current: QListWidgetItem | None, _previous: object) -> None:
        group = None if current is None else current.data(256)
        self.group_selected.emit(group if isinstance(group, GroupInfo) else None)
