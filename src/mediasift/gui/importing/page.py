"""The Import page: pick a source and a target, preview every copy, then copy the new files.

Nothing changes on disk until the person has seen the table and said yes, and the source is
never changed at all. The plan is made by a job on the library worker and comes back whole;
the table shows the first few thousand rows and says how many are left. Copying is a job too,
and its result tells where to find Undo (the History page), since every copy is logged first.
"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import ORGANIZE_TEMPLATE, ImportInfo, ImportPlanInfo, JobContext, Library
from mediasift.gui.common import describe_error
from mediasift.gui.flow import WrapLabel
from mediasift.gui.i18n import tr
from mediasift.gui.importing.model import ImportModel
from mediasift.gui.importing.text import (
    confirmation_text,
    describe_result,
    left_out_text,
    plan_summary,
)
from mediasift.gui.messages import library_text
from mediasift.gui.organize.model import (
    DATE,
    DATE_SOURCE,
    DESTINATION,
    NOTES,
    SOURCE,
)
from mediasift.gui.organize.page import (
    CHECK_DELAY_MS,
    LEFT_OUT_LINES,
    Confirmer,
    FolderChooser,
    check_template,
)
from mediasift.gui.organize.text import TEMPLATE_FIELDS
from mediasift.gui.worker import LibraryWorker


def ask_for_source(parent: QWidget) -> str | None:
    """The system's folder dialog for the card or folder to import from. Tests replace it."""
    chosen = QFileDialog.getExistingDirectory(
        parent, tr("Choose the card or folder to import from")
    )
    return chosen or None


def ask_for_target(parent: QWidget) -> str | None:
    """The system's folder dialog for where the copies go. Tests replace it."""
    chosen = QFileDialog.getExistingDirectory(parent, tr("Choose the folder to import into"))
    return chosen or None


def ask_to_confirm(parent: QWidget, text: str) -> bool:
    """The system's yes/no question. Tests replace it."""
    answer = QMessageBox.question(
        parent,
        tr("Import the files"),
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def size_of_new_files(plan: ImportPlanInfo) -> int:
    """The bytes an import would copy. Only the new files are looked at, on the worker thread."""
    total = 0
    for file in plan.files:
        try:
            total += file.source.stat().st_size
        except OSError:
            continue  # gone since the plan: the import will say so
    return total


class ImportPage(QWidget):
    """Source, target, template, preview table, and the button that copies the files."""

    previewed = Signal()  # a plan is shown
    imported = Signal(object)  # the ImportInfo of a finished run

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("importPage")
        self.worker = worker
        self.choose_source_folder: FolderChooser = ask_for_source
        self.choose_target_folder: FolderChooser = ask_for_target
        self.confirm: Confirmer = ask_to_confirm
        self.plan: ImportPlanInfo | None = None
        self.new_bytes = 0
        self._planned_for: tuple[str, str, str] | None = None
        self._generation = 0
        self._check_generation = 0
        self._template_error: str | None = None
        self._busy = False

        self._build()
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(CHECK_DELAY_MS)
        self._check_timer.timeout.connect(self.check_template)
        self.source_edit.textChanged.connect(self._inputs_changed)
        self.target_edit.textChanged.connect(self._inputs_changed)
        self.template_edit.textChanged.connect(self._template_changed)
        worker.busy_changed.connect(self._update_buttons)
        self._update_buttons()

    # --- building ---

    def _path_edit(self, name: str, placeholder: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setObjectName(name)
        edit.setPlaceholderText(placeholder)
        # Paths and templates are code: a right-to-left layout would mirror their braces.
        edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        return edit

    def _button(self, name: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        return button

    def _build(self) -> None:
        self.source_edit = self._path_edit("importSource", tr("The card or folder to copy from"))
        self.choose_source_button = self._button("importChooseSource", tr("Choose…"))
        self.choose_source_button.clicked.connect(self.choose_source)
        self.target_edit = self._path_edit(
            "importTarget", tr("The folder the files are copied into")
        )
        self.choose_target_button = self._button("importChooseTarget", tr("Choose…"))
        self.choose_target_button.clicked.connect(self.choose_target)

        self.template_edit = self._path_edit("importTemplate", "")
        self.template_edit.setText(ORGANIZE_TEMPLATE)
        self.default_button = self._button("importDefault", tr("Default template"))
        self.default_button.clicked.connect(self.use_default_template)
        self.template_status = QLabel(tr("The template is valid."))
        self.template_status.setObjectName("importTemplateStatus")
        self.template_status.setWordWrap(True)
        hint = QLabel(tr("Fields you can use: {fields}", fields=TEMPLATE_FIELDS))
        hint.setObjectName("importTemplateHint")
        hint.setWordWrap(True)

        self.preview_button = self._button("importPreview", tr("Preview"))
        self.preview_button.clicked.connect(self.preview)
        self.run_button = self._button("importRun", tr("Import…"))
        self.run_button.clicked.connect(self.start_import)

        self.summary = WrapLabel(
            tr("Choose the source and the folder, then press Preview. Nothing changes yet.")
        )
        self.summary.setObjectName("importSummary")

        self.model = ImportModel()
        self.table = QTableView()
        self.table.setObjectName("importTable")
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        # The two paths are what a person reads: they share what the other columns leave.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column in (SOURCE, DESTINATION):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column in (DATE, DATE_SOURCE):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(NOTES, 150)
        self.more_label = QLabel("")
        self.more_label.setObjectName("importMore")
        self.more_label.setWordWrap(True)
        self.left_out = QPlainTextEdit()
        self.left_out.setObjectName("importLeftOut")
        self.left_out.setReadOnly(True)
        self.left_out.setMaximumHeight(110)
        self.left_out.hide()
        self.result = QPlainTextEdit()
        self.result.setObjectName("importResult")
        self.result.setReadOnly(True)
        self.result.setMaximumHeight(110)
        self.result.hide()

        layout = QVBoxLayout(self)
        layout.addLayout(self._row(tr("Source:"), self.source_edit, self.choose_source_button))
        layout.addLayout(self._row(tr("Folder:"), self.target_edit, self.choose_target_button))
        layout.addLayout(self._row(tr("Template:"), self.template_edit, self.default_button))
        layout.addWidget(self.template_status)
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addWidget(self.preview_button)
        buttons.addWidget(self.run_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.more_label)
        layout.addWidget(QLabel(tr("Not copied:")))
        layout.addWidget(self.left_out)
        layout.addWidget(self.result)

    @staticmethod
    def _row(label: str, edit: QWidget, button: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(edit, 1)
        row.addWidget(button)
        return row

    # --- inputs ---

    @property
    def source(self) -> str:
        return self.source_edit.text().strip()

    @property
    def target(self) -> str:
        return self.target_edit.text().strip()

    @property
    def template(self) -> str:
        return self.template_edit.text()

    def choose_source(self) -> None:
        chosen = self.choose_source_folder(self)
        if chosen:
            self.source_edit.setText(chosen)

    def choose_target(self) -> None:
        chosen = self.choose_target_folder(self)
        if chosen:
            self.target_edit.setText(chosen)

    def use_default_template(self) -> None:
        self.template_edit.setText(ORGANIZE_TEMPLATE)

    def _inputs(self) -> tuple[str, str, str]:
        return (self.source, self.target, self.template)

    def _inputs_changed(self, _text: str = "") -> None:
        """Another source, folder or template makes the table on show out of date: dropped."""
        if self.plan is not None and self._planned_for != self._inputs():
            self._clear_preview(
                tr("The source, the folder or the template changed. Press Preview again.")
            )
        self._update_buttons()

    def _template_changed(self, _text: str) -> None:
        self._template_error = None
        self.template_status.setText(tr("Checking the template…"))
        self._check_timer.start()
        self._inputs_changed()

    def check_template(self) -> None:
        """Ask the library whether the template parses; the answer says why when it does not."""
        self._check_generation += 1
        generation = self._check_generation
        template = self.template
        self.worker.submit(
            tr("Checking the template"),
            partial(check_template, template=template),
            on_done=partial(self._template_checked, generation, template),
            on_error=lambda _error: None,
            quiet=True,
        )

    def _template_checked(self, generation: int, template: str, problem: object) -> None:
        if generation != self._check_generation or template != self.template:
            return
        self._template_error = problem if isinstance(problem, str) else None
        if self._template_error is None:
            self.template_status.setText(tr("The template is valid."))
        else:
            self.template_status.setText(
                tr(
                    "The template cannot be used: {reason}",
                    reason=library_text(self._template_error),
                )
            )
        self._update_buttons()

    # --- preview ---

    def can_preview(self) -> bool:
        return (
            bool(self.source)
            and bool(self.target)
            and bool(self.template.strip())
            and self._template_error is None
            and not self.worker.busy
            and not self._busy
        )

    def preview(self) -> None:
        """Make the plan as a job and show it in the table. Nothing changes on disk."""
        if not self.can_preview():
            return
        source, target, template = self._inputs()
        self._clear_preview(tr("Reading what is new on the source…"))  # also a new generation
        generation = self._generation
        self.result.hide()

        def work(library: Library, job: JobContext) -> tuple[ImportPlanInfo, int]:
            plan = library.import_plan(source, target, template, None, job)
            return plan, size_of_new_files(plan)

        self.worker.submit(
            tr("Looking for new files to import"),
            work,
            on_done=partial(self._planned, generation, (source, target, template)),
            on_error=partial(self._plan_failed, generation),
            quiet=False,
        )
        self._update_buttons()

    def _planned(self, generation: int, inputs: tuple[str, str, str], answer: object) -> None:
        if generation != self._generation or not isinstance(answer, tuple) or len(answer) != 2:
            return
        plan, size = answer
        if not isinstance(plan, ImportPlanInfo) or not isinstance(size, int):
            return
        self.plan, self.new_bytes, self._planned_for = plan, size, inputs
        self.model.set_files(plan.files)
        self.summary.setText(plan_summary(plan, size))
        hidden = len(plan.files) - self.model.rowCount()
        self.more_label.setText(
            tr(
                "The table shows the first {shown} {shown:file|files}; {count} more "
                "{count:is|are} not shown and will be copied as well.",
                shown=self.model.limit,
                count=hidden,
            )
            if hidden > 0
            else ""
        )
        self.left_out.setPlainText(left_out_text(plan, LEFT_OUT_LINES))
        self.left_out.setVisible(bool(plan.known or plan.refused))
        self._update_buttons()
        self.previewed.emit()

    def _plan_failed(self, generation: int, error: BaseException) -> None:
        if generation == self._generation:
            self._clear_preview(describe_error(error))
            self._update_buttons()

    def _clear_preview(self, message: str) -> None:
        self._generation += 1  # a plan still on its way is not wanted any more
        self.plan = None
        self.new_bytes = 0
        self._planned_for = None
        self.model.set_files(())
        self.summary.setText(message)
        self.more_label.setText("")
        self.left_out.setPlainText("")
        self.left_out.hide()

    # --- importing ---

    def can_import(self) -> bool:
        return (
            self.plan is not None
            and bool(self.plan.files)
            and self._planned_for == self._inputs()
            and not self.worker.busy
            and not self._busy
        )

    def start_import(self) -> None:
        """Ask, then copy the files as a job. Answering no changes nothing."""
        plan, planned_for = self.plan, self._planned_for
        if plan is None or planned_for is None or not self.can_import():
            return
        if not self.confirm(self, confirmation_text(plan, self.new_bytes)):
            return
        source, target, template = planned_for
        self._busy = True
        self.summary.setText(tr("Copying the files…"))

        def work(library: Library, job: JobContext) -> tuple[ImportPlanInfo, ImportInfo]:
            return library.import_files(source, target, template, None, job)

        self.worker.submit(
            tr("Importing the files"),
            work,
            on_done=partial(self._imported, str(plan.target)),
            on_error=self._import_failed,
            quiet=False,
        )
        self._update_buttons()

    def _imported(self, folder: str, answer: object) -> None:
        self._busy = False
        if isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[1], ImportInfo):
            info = answer[1]
            self._show_result(describe_result(info, folder))
            self.imported.emit(info)
        self._clear_preview("")  # the files are copied: the old table no longer says what is new
        self._update_buttons()

    def _import_failed(self, error: BaseException) -> None:
        self._busy = False
        self._show_result(tr("Nothing was copied: {error}", error=describe_error(error)))
        self._clear_preview("")
        self._update_buttons()

    def _show_result(self, text: str) -> None:
        self.result.setPlainText(text)
        self.result.show()

    # --- buttons ---

    def refresh(self) -> None:
        """The window calls this when the page is shown or a job finished: nothing to read."""
        self._update_buttons()

    def _update_buttons(self, _busy: bool | None = None) -> None:
        self.preview_button.setEnabled(self.can_preview())
        self.run_button.setEnabled(self.can_import())
