"""The Tags page: a report on the tags of the sound files, and proposed fixes to tick.

Checking changes nothing. Fixing asks once, then runs as a job: for each file the library
makes a copy with the new tags, checks it and puts it in the file's place; the original goes
to the quarantine folder, and Undo on the History page brings it back.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import JobContext, Library, TagFixInfo, TagFixPlanInfo, TagReportInfo
from mediasift.gui.common import describe_error
from mediasift.gui.i18n import tr
from mediasift.gui.tags.model import FILE, NEW, OLD, TAG, WHY, FixModel
from mediasift.gui.tags.text import (
    confirmation_text,
    outcome_text,
    plan_text,
    refused_text,
    report_text,
)
from mediasift.gui.waveforms import let_go_of_files
from mediasift.gui.worker import LibraryWorker

Confirmer = Callable[[QWidget, str], bool]


def ask_to_confirm(parent: QWidget, text: str) -> bool:
    """The system's yes/no question. Tests replace it."""
    answer = QMessageBox.question(
        parent,
        tr("Fix the tags"),
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def look(library: Library, job: JobContext) -> tuple[TagReportInfo, TagFixPlanInfo]:
    """Work for the worker: the report and the fixes to choose from. Changes no file."""
    return library.tag_report(None, job), library.tag_fix_plan(None, None, None, job)


class TagsPage(QWidget):
    """The report, the table of fixes with a tick each, and the button that applies them."""

    checked = Signal()  # the report and the fixes are shown
    fixed = Signal(object)  # the TagFixInfo of a finished run

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("tagsPage")
        self.worker = worker
        self.confirm: Confirmer = ask_to_confirm
        self._busy = False
        self._build()
        self.model.ticks_changed.connect(self._update_buttons)
        worker.busy_changed.connect(self._update_buttons)
        self._update_buttons()

    # --- building ---

    def _build(self) -> None:
        intro = QLabel(
            tr(
                "Looks for missing and uneven tags in the sound files of the library, and "
                "proposes fixes. No text is ever changed by itself."
            )
        )
        intro.setObjectName("tagsIntro")
        intro.setWordWrap(True)
        self.check_button = self._button("tagsCheck", tr("Check the tags"), self.check)
        self.all_button = self._button("tagsAll", tr("Tick all"), lambda: self.model.tick_all(True))
        self.none_button = self._button(
            "tagsNone", tr("Tick none"), lambda: self.model.tick_all(False)
        )
        self.fix_button = self._button("tagsFix", tr("Fix the ticked tags…"), self.fix)
        self.summary = QLabel(tr("Press Check the tags. Nothing is changed by looking."))
        self.summary.setObjectName("tagsSummary")
        self.summary.setWordWrap(True)
        self.model = FixModel()
        self.table = self._make_table()
        self.report = self._text("tagsReport")
        self.report.hide()
        self.result = self._text("tagsResult")
        self.result.hide()

        buttons = QHBoxLayout()
        buttons.addWidget(self.check_button)
        buttons.addStretch(1)
        for button in (self.all_button, self.none_button, self.fix_button):
            buttons.addWidget(button)
        splitter = QSplitter(Qt.Orientation.Vertical)
        for widget in (self.table, self.report, self.result):
            splitter.addWidget(widget)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 2)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(buttons)
        layout.addWidget(self.summary)
        layout.addWidget(splitter, 1)

    def _button(self, name: str, text: str, slot: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.clicked.connect(slot)
        return button

    @staticmethod
    def _text(name: str) -> QPlainTextEdit:
        text = QPlainTextEdit()
        text.setObjectName(name)
        text.setReadOnly(True)
        return text

    def _make_table(self) -> QTableView:
        table = QTableView()
        table.setObjectName("tagsTable")
        table.setModel(self.model)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)  # ticks work anyway
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setWordWrap(False)  # a wrapped path shows its drive and nothing else
        table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        # The file and the reason are the long texts: they share what the tag and texts leave.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(TAG, QHeaderView.ResizeMode.ResizeToContents)
        for column in (FILE, WHY):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column in (OLD, NEW):
            header.resizeSection(column, 120)
        return table

    # --- checking ---

    def check(self) -> None:
        """Read the tags as a job, and show the report and the fixes."""
        if self.worker.busy or self._busy:
            return
        self._clear(tr("Reading the tags…"))
        self.result.hide()
        self.worker.submit(
            tr("Checking the tags"),
            look,
            on_done=self._looked,
            on_error=lambda error: self._clear(describe_error(error)),
            quiet=False,
        )

    def _looked(self, answer: object) -> None:
        if not isinstance(answer, tuple) or len(answer) != 2:
            return
        report, plan = answer
        if not isinstance(report, TagReportInfo) or not isinstance(plan, TagFixPlanInfo):
            return
        self.model.show(plan.fixes)
        self.summary.setText(plan_text(plan, report.files))
        texts = (report_text(report), refused_text(plan.refused))
        self.report.setPlainText("\n\n".join(text for text in texts if text))
        self.report.show()
        self._update_buttons()
        self.checked.emit()

    def _clear(self, message: str) -> None:
        self.model.show(())
        self.summary.setText(message)
        self.report.setPlainText("")
        self.report.hide()
        self._update_buttons()

    # --- fixing ---

    def fix(self) -> None:
        """Ask once, then change the ticked tags as a job. Answering no changes nothing."""
        edits = self.model.ticked()
        if not edits or self.worker.busy or self._busy:
            return
        tags = sum(len(changes) for changes in edits.values())
        if not self.confirm(self, confirmation_text(tags, len(edits))):
            return
        self._busy = True

        def work(library: Library, job: JobContext) -> TagFixInfo:
            let_go_of_files()  # Windows moves no file that is still being played or read
            return library.fix_tags(edits, job)

        self.worker.submit(
            tr("Fixing tags"),
            work,
            on_done=self._fixed,
            on_error=self._fix_failed,
            quiet=False,
        )
        self._update_buttons()

    def _fixed(self, info: object) -> None:
        self._busy = False
        if isinstance(info, TagFixInfo):
            self._show_result(outcome_text(info))
            # The table no longer says what is in the files.
            self._clear(tr("Press Check the tags again to see what is left."))
            self.fixed.emit(info)
        self._update_buttons()

    def _fix_failed(self, error: BaseException) -> None:
        self._busy = False
        self._show_result(tr("No tag was changed: {error}", error=describe_error(error)))
        self._update_buttons()

    def _show_result(self, text: str) -> None:
        self.result.setPlainText(text)
        self.result.show()

    # --- buttons ---

    def refresh(self) -> None:
        """The window calls this when the page is shown or a job finished: nothing to read."""
        self._update_buttons()

    def _update_buttons(self, _busy: bool | None = None) -> None:
        free = not self.worker.busy and not self._busy
        self.check_button.setEnabled(free)
        some = self.model.rowCount() > 0
        self.all_button.setEnabled(some)
        self.none_button.setEnabled(some)
        self.fix_button.setEnabled(free and bool(self.model.ticked()))
