"""The main window: pages on the left, the chosen page, and the job panel below."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import KINDS
from mediasift.gui.common import describe_error, kind_title
from mediasift.gui.history import HistoryPage
from mediasift.gui.i18n import tr
from mediasift.gui.jobs import JobPanel
from mediasift.gui.overview import OverviewPage
from mediasift.gui.review import ReviewPage
from mediasift.gui.worker import LibraryWorker

OVERVIEW = "overview"
HISTORY = "history"


class ErrorBanner(QWidget):
    """A message across the top that stays until closed; never a blocking dialog."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("errorBanner")
        self.text = QLabel("")
        self.text.setObjectName("errorText")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        close = QPushButton(tr("Close"))
        close.setObjectName("errorClose")
        close.clicked.connect(self.hide)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.addWidget(self.text, 1)
        layout.addWidget(close)
        self.setStyleSheet("#errorBanner { background: #fde2e1; } #errorText { color: #7a1010; }")
        self.hide()

    def show_message(self, message: str) -> None:
        self.text.setText(message)
        self.show()


class MainWindow(QMainWindow):
    """Everything in one window. The worker must be started by the caller."""

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mainWindow")
        self.setWindowTitle("MediaSift")
        self.resize(1200, 800)
        self.worker = worker

        self.overview = OverviewPage(worker)
        self.reviews = {kind: ReviewPage(worker, kind) for kind in KINDS}
        self.history = HistoryPage(worker)
        self.pages: dict[str, QWidget] = {
            OVERVIEW: self.overview,
            **self.reviews,
            HISTORY: self.history,
        }
        titles = {OVERVIEW: tr("Overview"), HISTORY: tr("History")}
        titles.update({kind: kind_title(kind) for kind in KINDS})

        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setMaximumWidth(220)
        self.stack = QStackedWidget()
        self._keys: list[str] = []
        for key, page in self.pages.items():
            self.nav.addItem(titles[key])
            self.stack.addWidget(page)
            self._keys.append(key)
        self.nav.currentRowChanged.connect(self._switch)

        self.banner = ErrorBanner()
        self.jobs = JobPanel(worker)

        body = QHBoxLayout()
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.banner)
        layout.addLayout(body, 1)
        layout.addWidget(self.jobs)
        self.setCentralWidget(central)

        worker.opened.connect(self._opened)
        worker.open_failed.connect(self._open_failed)
        worker.failed.connect(self._failed)
        worker.changed.connect(self.refresh)
        self.nav.setCurrentRow(0)

    @property
    def current_page(self) -> str:
        return self._keys[self.stack.currentIndex()]

    def show_page(self, key: str) -> None:
        self.nav.setCurrentRow(self._keys.index(key))

    def refresh(self) -> None:
        """Read again what the overview and the page in front show."""
        if self.worker.directory is None:
            return
        self.overview.refresh()
        page = self.pages[self.current_page]
        if page is not self.overview:
            refresh = getattr(page, "refresh", None)
            if callable(refresh):
                refresh()

    def show_error(self, message: str) -> None:
        self.banner.show_message(message)

    # --- signals ---

    def _switch(self, row: int) -> None:
        if row < 0:
            return
        self.stack.setCurrentIndex(row)
        self.refresh()

    def _opened(self, directory: object) -> None:
        self.setWindowTitle(tr("MediaSift — {folder}", folder=directory))
        self.refresh()

    def _open_failed(self, error: object) -> None:
        if isinstance(error, BaseException):
            self.show_error(
                tr("The library cannot be opened: {reason}", reason=describe_error(error))
            )
        for button in self.overview.buttons.values():
            button.setEnabled(False)

    def _failed(self, label: str, error: object) -> None:
        if isinstance(error, BaseException):
            self.show_error(f"{label}: {describe_error(error)}")

    def closeEvent(self, event: QCloseEvent) -> None:
        self.worker.close()
        super().closeEvent(event)
