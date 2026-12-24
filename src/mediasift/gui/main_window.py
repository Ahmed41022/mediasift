"""The main window: the list of pages, the chosen page, and the job panel below.

In a right-to-left language the whole window is mirrored by Qt (the list of pages moves to
the right). Changing the language makes the pages again in the new language, inside the
same window and on the same library worker; see ``MainWindow.set_language``.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QLibraryInfo, Qt, QTranslator
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import KINDS, JobContext, Library
from mediasift.gui import i18n
from mediasift.gui.common import describe_error, kind_title
from mediasift.gui.compare import AudioCompareView
from mediasift.gui.history import HistoryPage
from mediasift.gui.i18n import tr
from mediasift.gui.importing import ImportPage
from mediasift.gui.jobs import JobPanel
from mediasift.gui.organize import OrganizePage
from mediasift.gui.overview import OverviewPage
from mediasift.gui.phone import PhonePage, PhoneService
from mediasift.gui.review import ReviewPage
from mediasift.gui.rules import RulesPage, RulesState
from mediasift.gui.sound import wait_for_sounds
from mediasift.gui.tags import TagsPage
from mediasift.gui.worker import LibraryWorker

OVERVIEW = "overview"
ORGANIZE = "organize"
TAGS = "tags"
RULES = "rules"
IMPORT = "import"
PHONE = "phone"
HISTORY = "history"

_qt_translator: QTranslator | None = None


def use_language(code: str) -> None:
    """Make ``code`` the language of the texts made from now on, and lay the window out for it.

    Qt's own words (the Yes and No of a question, the folder dialog) follow when Qt ships a
    translation for the language. The layout direction is set after the translation is
    installed, so it is ours and not the one Qt would guess from its translation.
    """
    i18n.set_language(code)
    _install_qt_translation(code)
    right_to_left = i18n.is_right_to_left(code)
    QApplication.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if right_to_left else Qt.LayoutDirection.LeftToRight
    )


def _install_qt_translation(code: str) -> None:
    global _qt_translator
    if _qt_translator is not None:
        QCoreApplication.removeTranslator(_qt_translator)
        _qt_translator = None
    if code == i18n.ENGLISH:
        return
    translator = QTranslator()
    folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load(f"qtbase_{code}", folder):
        QCoreApplication.installTranslator(translator)
        _qt_translator = translator


def _nothing(_library: Library, _job: JobContext) -> None:
    """Work that does nothing: its answer marks a point in the worker's queue."""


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
        self.resize(1200, 800)
        self.worker = worker
        self._open_error: BaseException | None = None
        self._retired: list[QWidget] = []
        self.rules_state = RulesState()  # drafts outlive a change of language
        self.phone = PhoneService(worker, parent=self)  # and so does the phone's server
        self.phone.decided.connect(self._phone_decided)
        self._make_language_menu()
        self._build(OVERVIEW)

        worker.opened.connect(self._opened)
        worker.open_failed.connect(self._open_failed)
        worker.failed.connect(self._failed)
        worker.changed.connect(self.refresh)

    # --- building, and building again in another language ---

    def _build(self, page: str) -> None:
        """The pages, the list of pages, the banner and the job panel, in the language in use."""
        self.overview = OverviewPage(self.worker)
        self.reviews = {kind: ReviewPage(self.worker, kind) for kind in KINDS}
        for review in self.reviews.values():
            review.asking.connect(self.phone.hold)
            self.phone.writing.connect(review.phone_writing)
        self.organize = OrganizePage(self.worker)
        self.tags = TagsPage(self.worker)
        self.rules = RulesPage(self.worker, self.rules_state)
        self.importing = ImportPage(self.worker)
        self.phone_page = PhonePage(self.worker, self.phone)
        self.history = HistoryPage(self.worker)
        self.pages: dict[str, QWidget] = {
            OVERVIEW: self.overview,
            **self.reviews,
            ORGANIZE: self.organize,
            TAGS: self.tags,
            RULES: self.rules,
            IMPORT: self.importing,
            PHONE: self.phone_page,
            HISTORY: self.history,
        }
        titles = {
            OVERVIEW: tr("Overview"),
            ORGANIZE: tr("Organize"),
            TAGS: tr("Tags"),
            RULES: tr("Rules"),
            IMPORT: tr("Import"),
            PHONE: tr("Phone"),
            HISTORY: tr("History"),
        }
        titles.update({kind: kind_title(kind) for kind in KINDS})

        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setMinimumWidth(160)  # wide enough for every page name, whatever the font
        self.nav.setMaximumWidth(220)
        self.stack = QStackedWidget()
        self._keys: list[str] = []
        for key, widget in self.pages.items():
            self.nav.addItem(titles[key])
            self.stack.addWidget(widget)
            self._keys.append(key)
        self.nav.currentRowChanged.connect(self._switch)

        self.banner = ErrorBanner()
        self.jobs = JobPanel(self.worker)

        body = QHBoxLayout()
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)
        central = QWidget()
        central.setObjectName("centralPages")
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.banner)
        layout.addLayout(body, 1)
        layout.addWidget(self.jobs)
        self.setCentralWidget(central)

        self._show_title()
        self._show_language()
        if self._open_error is not None:
            self._open_failed(self._open_error)
        self.nav.setCurrentRow(self._keys.index(page))  # reads the library when it is open

    def _make_language_menu(self) -> None:
        self.language_menu = self.menuBar().addMenu("")
        self.language_menu.setObjectName("languageMenu")
        group = QActionGroup(self)
        group.setExclusive(True)
        self.language_actions: dict[str, QAction] = {}
        for code in i18n.languages():
            action = QAction(i18n.language_name(code), self)
            action.setObjectName(f"language_{code}")
            action.setCheckable(True)
            action.setData(code)
            group.addAction(action)
            self.language_menu.addAction(action)
            self.language_actions[code] = action
        group.triggered.connect(self._language_chosen)

    def _show_language(self) -> None:
        self.language_menu.setTitle(tr("Language"))
        action = self.language_actions.get(i18n.language())
        if action is not None:
            action.setChecked(True)

    def _language_chosen(self, action: QAction) -> None:
        code = action.data()
        if isinstance(code, str):
            self.set_language(code)

    def set_language(self, code: str) -> None:
        """Show the window in ``code``, right to left when the language is written so.

        Every page is made again: that is the one way to be sure no text stays in the old
        language. The library worker, the window and the page in front stay. The old pages
        are hidden at once and deleted only when the worker has answered everything they
        asked for (see ``_when_worker_quiet``), since an answer may call back into them.
        """
        if code == i18n.language():
            use_language(code)
            return
        page = self.current_page
        use_language(code)
        self.phone.set_language(code)
        old = self.takeCentralWidget()
        if old is not None:
            old.hide()
            self._retired.append(old)
            self._when_worker_quiet(self._bury_retired)
        self._build(page)

    def _bury_retired(self) -> None:
        for widget in self._retired:
            widget.deleteLater()
        self._retired.clear()

    def _when_worker_quiet(self, then: Callable[[], None]) -> None:
        """Call ``then`` once every piece of work submitted so far, and any it led to, is answered.

        The worker answers in the order work was submitted. A marker's answer therefore
        means everything before it was answered; when no other work was submitted between
        two markers, nothing at all is waiting, and no answer can reach a retired page.
        """
        label = tr("Switching the language")
        last = [0]
        finished = [False]

        def answered(_result: object = None) -> None:
            if finished[0]:
                return
            marker = self.worker.submit(
                label, _nothing, on_done=answered, on_error=answered, quiet=True
            )
            if marker == last[0] + 1:
                finished[0] = True
                then()
            last[0] = marker

        last[0] = self.worker.submit(
            label, _nothing, on_done=answered, on_error=answered, quiet=True
        )

    @property
    def retired_pages(self) -> int:
        """Old pages still waiting to be deleted after a change of language."""
        return len(self._retired)

    # --- pages ---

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

    def _phone_decided(self) -> None:
        """A phone changed decisions: the review page in front reads them, in place."""
        page = self.pages[self.current_page]
        if isinstance(page, ReviewPage):
            page.read_again()

    def show_error(self, message: str) -> None:
        self.banner.show_message(message)

    def _show_title(self) -> None:
        directory = self.worker.directory
        if directory is None:
            self.setWindowTitle("MediaSift")
        else:
            self.setWindowTitle(tr("MediaSift — {folder}", folder=directory))

    # --- signals ---

    def _switch(self, row: int) -> None:
        if row < 0:
            return
        self.stack.setCurrentIndex(row)
        self.refresh()

    def _opened(self, _directory: object) -> None:
        self._show_title()
        self.refresh()

    def _open_failed(self, error: object) -> None:
        if isinstance(error, BaseException):
            self._open_error = error
            self.show_error(
                tr("The library cannot be opened: {reason}", reason=describe_error(error))
            )
        for button in self.overview.buttons.values():
            button.setEnabled(False)

    def _failed(self, label: str, error: object) -> None:
        if isinstance(error, BaseException):
            self.show_error(tr("{subject}: {detail}", subject=label, detail=describe_error(error)))

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.rules.may_close():
            event.ignore()
            return
        for page in self.reviews.values():
            if isinstance(page.compare, AudioCompareView):
                page.compare.let_go()  # the library closes only after a running job
        self.phone.shutdown()  # before the library closes: what it waits for is answered
        self.worker.close()
        wait_for_sounds(2.0)  # so that no decoder outlives the window
        super().closeEvent(event)
