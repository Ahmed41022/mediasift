"""One kind of group to review: the list beside the comparison.

From 4.1: ``ReviewPage(worker, kind)`` with ``refresh()``. Task 4.4 adds the keyboard review.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSplitter, QVBoxLayout, QWidget

from mediasift.gui.compare import CompareView
from mediasift.gui.groups import GroupsPage
from mediasift.gui.worker import LibraryWorker


class ReviewPage(QWidget):
    """Groups of ``kind`` on one side, the selected group's files on the other."""

    def __init__(self, worker: LibraryWorker, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(f"review_{kind}")
        self.kind = kind
        self.groups = GroupsPage(worker, kind)
        self.compare = CompareView(worker)
        self.groups.group_selected.connect(self.compare.show_group)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.groups)
        splitter.addWidget(self.compare)
        splitter.setStretchFactor(1, 3)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

    def refresh(self) -> None:
        self.groups.refresh()
