"""Side-by-side view of the files of one group.

Placeholder from 4.1 with the contract later tasks keep: ``CompareView(worker)`` and
``show_group(group)`` taking an ``api.GroupInfo`` or None. Task 4.3 replaces the inside with
synchronised zoom and pan and the metadata differences.
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from mediasift.api import GroupInfo
from mediasift.gui.common import human_size
from mediasift.gui.i18n import tr
from mediasift.gui.worker import LibraryWorker


class CompareView(QWidget):
    """The members of the selected group."""

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("compareView")
        self._worker = worker
        self.group: GroupInfo | None = None
        self.text = QLabel(tr("Choose a group to compare its files."))
        self.text.setObjectName("compareText")
        self.text.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addStretch(1)

    def show_group(self, group: GroupInfo | None) -> None:
        self.group = group
        if group is None:
            self.text.setText(tr("Choose a group to compare its files."))
            return
        lines = [f"{m.path}  ({human_size(m.size)})" for m in group.members]
        self.text.setText("\n".join(lines))
