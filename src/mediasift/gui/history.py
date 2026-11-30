"""Past removal and undo sessions.

Placeholder from 4.1 with the contract later tasks keep: ``HistoryPage(worker)`` and
``refresh()``. Task 4.5 adds the details and undo.
"""

from __future__ import annotations

from PySide6.QtWidgets import QListWidget, QVBoxLayout, QWidget

from mediasift.api import JobContext, Library, SessionInfo
from mediasift.gui.common import when
from mediasift.gui.i18n import tr
from mediasift.gui.worker import LibraryWorker


class HistoryPage(QWidget):
    """The operation log, newest first."""

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("historyPage")
        self._worker = worker
        self.list = QListWidget()
        self.list.setObjectName("sessionList")
        layout = QVBoxLayout(self)
        layout.addWidget(self.list)

    def refresh(self) -> None:
        def work(library: Library, _job: JobContext) -> tuple[SessionInfo, ...]:
            return library.history()

        self._worker.submit(tr("Reading the history"), work, on_done=self._show, quiet=True)

    def _show(self, sessions: object) -> None:
        self.list.clear()
        if not isinstance(sessions, tuple):
            return
        for session in sessions:
            if isinstance(session, SessionInfo):
                self.list.addItem(
                    f"#{session.id}  {session.kind}  {session.state}  {when(session.created_at)}"
                )
